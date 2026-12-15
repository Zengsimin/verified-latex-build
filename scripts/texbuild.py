"""Build LaTeX in a fresh work copy and report source-specific diagnostics."""
import argparse
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import xml.etree.ElementTree as ET

ENGINES = ("auto", "pdflatex", "xelatex", "lualatex", "tectonic")
GENERATED = {".aux", ".bcf", ".blg", ".fls", ".log", ".toc", ".lof", ".lot", ".out", ".synctex",
             ".xdv", ".dvi", ".nav", ".snm", ".vrb"}
OMIT = {".git", ".svn", "__pycache__", ".DS_Store"}
FATAL_COMMANDS = (r"undefined control sequence", r"missing \$ inserted", r"extra \}", r"runaway argument",
                  r"emergency stop", r"fatal error", r"capacity exceeded", r"not a valid", r"can't find file")
RERUN = re.compile(r"rerun to get|label\(s\) may have changed|please \(re\)run|rerunfilecheck.*(changed|rerun)", re.I)
FILE_LINE = re.compile(r"^(?:(?:error|warning):\s*)?(.+?):(\d+):\s*(.+)$", re.I)
DUPLICATE = re.compile(r"(?:multiply[- ]defined|duplicate (?:destination|identifier)|same identifier)", re.I)
UNDEFINED = re.compile(r"(?:citation|reference)\s+.+?\s+(?:is |are )?undefined|undefined (?:citations|references)", re.I)


def sha(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def string_path(path):
    return path.as_posix()


def safe_path(root, relative):
    rel = Path(relative)
    if rel.is_absolute() or ".." in rel.parts or any(part.startswith("-") for part in rel.parts):
        raise ValueError(f"expected a project-relative filename: {relative}")
    resolved = (root / rel).resolve()
    resolved.relative_to(root)
    return resolved


def copy_project(project, work, main, keep_bbl):
    manifest = {}
    work.mkdir()
    for directory, folders, files in os.walk(project):
        base = Path(directory)
        for name in folders:
            if name not in OMIT and (base / name).is_symlink():
                raise ValueError(f"symbolic directory must be materialized before building: {base / name}")
        folders[:] = [name for name in folders if name not in OMIT]
        for name in files:
            original = base / name
            relative = original.relative_to(project)
            if (name in OMIT or original.suffix.lower() in GENERATED or name.endswith((".synctex.gz", ".run.xml", ".fdb_latexmk"))
                    or (original.suffix.lower() == ".bbl" and not keep_bbl)
                    or relative in {main.with_suffix(".pdf"), Path(main.stem + ".pdf")}):
                continue
            if original.is_symlink() or not original.is_file():
                raise ValueError(f"project inputs must be regular files: {relative}")
            target = work / relative
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(original, target)
            manifest[string_path(relative)] = sha(target)
    return dict(sorted(manifest.items()))


def diagnostics(log, project_files):
    tags = []
    for raw in log.splitlines():
        line = raw.strip()
        if not line:
            continue
        match = FILE_LINE.match(line)
        loc = {}
        if match:
            name = match[1].removeprefix("./")
            if name not in project_files and name + ".tex" in project_files:
                name += ".tex"
            loc = {"file": name, "line": int(match[2])}
        message = match[3] if match else line
        text = message.lower()
        if re.search(r"(?:file|cannot find|couldn't open).*(?:\.sty|\.cls).*(?:not found|could not|no such)", text):
            kind, severity = "missing_package_or_class", "error"
        elif "requires either xetex" in text or "requires xetex" in text or "requires luatex" in text or "cannot-use-pdftex" in text:
            kind, severity = "engine_mismatch", "error"
        elif "fontspec error" in text or re.search(r"(?:font .*?(?:not found|cannot be found|not loadable)|missing character:)", text):
            kind, severity = "font_or_glyph", "error" if "missing character:" not in text else "warning"
        elif any(re.search(pattern, text) for pattern in FATAL_COMMANDS) or message.startswith(("!", "error:")):
            kind, severity = "tex_error", "error"
        elif UNDEFINED.search(message):
            kind, severity = "unresolved_cross_reference", "warning"
        elif DUPLICATE.search(message):
            kind, severity = "duplicate_label_or_destination", "warning"
        elif re.search(r"overfull \\[hv]box", text):
            kind, severity = "overfull_box", "warning"
        elif RERUN.search(message):
            kind, severity = "rerun_required", "warning"
        elif re.search(r"(?:file .*not found|could not open.*(?:bib|png|pdf)|there were undefined citations)", text):
            kind, severity = "missing_input", "warning"
        else:
            continue
        tags.append({"kind": kind, "severity": severity, "message": message, **loc})
    return list({json.dumps(row, sort_keys=True): row for row in tags}.values())


def text_of(path):
    return path.read_text(encoding="utf-8", errors="replace") if path.is_file() else ""


def execute(argv, work, report, logs, timeout, env):
    i = len(report["commands"]) + 1
    entry = {"argv": argv, "working_directory": "project", "output": f"logs/{i:02d}-{argv[0]}.txt"}
    try:
        proc = subprocess.run(argv, cwd=work, env=env, stdin=subprocess.DEVNULL,
                              capture_output=True, timeout=timeout)
        value = proc.stdout + proc.stderr
        entry["returncode"] = proc.returncode
    except subprocess.TimeoutExpired as err:
        value = (err.stdout or b"") + (err.stderr or b"")
        entry.update({"returncode": None, "timed_out": True})
    except FileNotFoundError:
        value = f"Missing executable: {argv[0]}".encode()
        entry.update({"returncode": None, "unavailable": True})
    (logs.parent / entry["output"]).write_bytes(value)
    report["commands"].append(entry)
    return entry, value.decode("utf-8", errors="replace")


def version(exe, work, env):
    try:
        proc = subprocess.run([exe, "--version"], cwd=work, env=env, capture_output=True, timeout=8)
        return proc.stdout.decode("utf-8", errors="replace").splitlines()[0] if proc.stdout else None
    except (OSError, subprocess.TimeoutExpired):
        return None


def local_biber_sources(work, bcf):
    for node in ET.parse(bcf).iter():
        if node.tag.rsplit("}", 1)[-1] == "datasource":
            if node.get("type", "file") != "file" or not (node.text or "").strip() or "://" in node.text:
                raise ValueError("Biber source must be a local project file")
            safe_path(work, node.text.strip())


def bib_settings(work, job, option):
    if option == "none":
        return None, None
    bcf = work / (job + ".bcf")
    if option == "biber" or (option == "auto" and bcf.is_file()):
        if not bcf.is_file():
            raise ValueError("Biber was requested but no .bcf file was generated")
        local_biber_sources(work, bcf)
        return "biber", sha(bcf)
    inputs = [p for p in sorted(work.rglob("*.aux")) if p.is_file()]
    lines = [line for p in inputs for line in text_of(p).splitlines()
             if line.startswith(("\\bibdata{", "\\bibstyle{", "\\citation{"))]
    if option == "bibtex" or any(line.startswith("\\bibdata{") for line in lines):
        owners = [p for p in inputs if re.search(r"(?m)^\\bibdata\{", text_of(p))]
        if len(owners) > 1 or (owners and owners[0] != work / (job + ".aux")):
            raise ValueError("multiple or chapter-local bibliographies require the documented project recipe")
        return "bibtex", hashlib.sha256("\n".join(lines).encode()).hexdigest()
    return None, None


def auxiliary_state(work):
    relevant = {".aux", ".toc", ".lof", ".lot", ".out", ".bbl", ".nav", ".snm"}
    return {string_path(p.relative_to(work)): sha(p) for p in sorted(work.rglob("*"))
            if p.is_file() and p.suffix.lower() in relevant}


def fls_dependencies(work, stem, original_files):
    local, external = set(), set()
    for line in text_of(work / (stem + ".fls")).splitlines():
        if not line.startswith("INPUT "):
            continue
        name = line.removeprefix("INPUT ").strip()
        value = (work / Path(name)).resolve()
        try:
            rel = value.relative_to(work).as_posix()
        except ValueError:
            external.add(value.name)
        else:
            if rel in original_files:
                local.add(rel)
    return {"recorded_project_inputs": sorted(local), "installed_file_names": sorted(external)}


def run_texlive(engine, work, main, args, report, logs, env):
    last_state, last_bibliography = None, None
    last_output = ""
    for _ in range(args.max_passes):
        argv = [engine, "-no-shell-escape", "-interaction=nonstopmode", "-halt-on-error",
                "-file-line-error", "-recorder", "./" + main.as_posix()]
        row, last_output = execute(argv, work, report, logs, args.timeout, env)
        if row["returncode"] != 0:
            return "build_failed", last_output
        backend, signature = bib_settings(work, main.stem, args.bib)
        if backend and (backend, signature) != last_bibliography:
            report["versions"][backend] = version(backend, work, env)
            argv = [backend]
            if backend == "biber":
                argv.append("--noconf")
            argv.append(main.stem)
            row, last_output = execute(argv, work, report, logs, args.timeout, env)
            if row["returncode"] != 0:
                return "bibliography_failed", last_output
            last_bibliography = backend, signature
            last_state = None
            continue
        final_log = text_of(work / (main.stem + ".log"))
        state = auxiliary_state(work)
        if state == last_state and not RERUN.search(final_log):
            return "ran", last_output
        last_state = state
    return "pass_limit_reached", last_output


def run_tectonic(work, main, args, report, logs, env):
    if args.bib in ("biber", "none"):
        raise ValueError("select a TeX Live engine for Biber or an explicitly suppressed bibliography pass")
    argv = ["tectonic", "--untrusted", "--only-cached", "--keep-logs", "--keep-intermediates",
            "--outdir", ".", "--color", "never"]
    argv.append("./" + main.as_posix())
    row, output = execute(argv, work, report, logs, args.timeout, env)
    report["reported_tex_passes"] = len(re.findall(r"(?m)^note: (?:Running|Rerunning) TeX", output))
    report["reported_bibtex_passes"] = len(re.findall(r"(?im)^note: (?:Running|Rerunning) BibTeX", output))
    return ("ran" if row["returncode"] == 0 else "build_failed"), output


def build(args):
    project = Path(args.project).resolve()
    base = Path(args.output).resolve()
    if not project.is_dir():
        raise ValueError("project must be a directory")
    if base == project or project in base.parents:
        raise ValueError("build directory must be outside the input project")
    source = safe_path(project, args.main)
    main = source.relative_to(project)
    if source.suffix != ".tex" or not source.is_file() or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._-]*", source.stem):
        raise ValueError("main must be an existing .tex file with a simple job name")
    if not 2 <= args.max_passes <= 12 or not 5 <= args.timeout <= 600:
        raise ValueError("max-passes is 2–12 and timeout 5–600 seconds")
    base.mkdir(parents=True, exist_ok=False)
    logs = base / "logs"
    logs.mkdir()
    work = base / "project"
    engine = args.engine
    if engine == "auto":
        engine = next((name for name in ("tectonic", "pdflatex", "xelatex", "lualatex") if shutil.which(name)), None)
    report = {"schema": "verified-latex-build/v1", "main": main.as_posix(), "engine": engine,
              "versions": {}, "commands": [], "diagnostics": [], "pdf": None,
              "status": "unavailable", "source_date_epoch": args.epoch}
    try:
        report["source_sha256"] = copy_project(project, work, main, args.keep_bbl)
        if not engine or not shutil.which(engine):
            report["diagnostics"] = [{"kind": "engine_unavailable", "message": "No requested TeX engine in PATH."}]
        else:
            env = os.environ.copy()
            for key in ("TEXINPUTS", "BIBINPUTS", "BSTINPUTS", "TEXMFOUTPUT", "TEXMFCNF", "shell_escape"):
                env.pop(key, None)
            env.update({"openin_any": "p", "openout_any": "p", "TECTONIC_UNTRUSTED_MODE": "1"})
            if args.epoch is not None:
                env["SOURCE_DATE_EPOCH"] = str(args.epoch)
                env["FORCE_SOURCE_DATE"] = "1"
            elif "SOURCE_DATE_EPOCH" in env:
                report["source_date_epoch"] = env["SOURCE_DATE_EPOCH"]
            report["versions"][engine] = version(engine, work, env)
            runner = run_tectonic if engine == "tectonic" else lambda *a: run_texlive(engine, *a)
            status, output = runner(work, main, args, report, logs, env)
            last_log = work / (main.stem + ".log")
            spot = text_of(last_log)
            report["log"] = "project/" + last_log.name if last_log.is_file() else None
            report["distribution_details"] = [line for line in spot.splitlines() if line.startswith(
                ("This is ", "LaTeX2e <", "L3 programming layer <", "Document Class: ", "Package: ", "File: ")
            )]
            # Successful initial passes may warn about cross references that later resolve.
            report["diagnostics"] = diagnostics(
                spot if status == "ran" and spot else output + "\n" + spot,
                report["source_sha256"],
            )
            errors = [row for row in report["diagnostics"] if row["severity"] == "error"]
            report["primary_error"] = next((row for row in errors if "line" in row), errors[0] if errors else None)
            pdf = work / (main.stem + ".pdf")
            if pdf.is_file():
                with pdf.open("rb") as stream:
                    fresh_pdf = stream.read(5) == b"%PDF-"
                if fresh_pdf:
                    report["pdf"] = {"path": "project/" + pdf.name, "sha256": sha(pdf)}
            if status == "ran" and not report["pdf"]:
                status = "pdf_missing"
            if status == "ran":
                status = "needs_review" if report["diagnostics"] else "built"
            report["status"] = status
            report["dependencies"] = fls_dependencies(work, main.stem, report["source_sha256"])
    except (ValueError, OSError, ET.ParseError) as exc:
        report["status"] = "blocked"
        report["diagnostics"].append({"kind": "build_setup", "message": str(exc)})
    (base / "report.json").write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    return report


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("project")
    parser.add_argument("main")
    parser.add_argument("output")
    parser.add_argument("--engine", choices=ENGINES, default="auto")
    parser.add_argument("--bib", choices=("auto", "bibtex", "biber", "none"), default="auto")
    parser.add_argument("--max-passes", type=int, default=6, help="TeX Live pass limit; Tectonic manages its own passes")
    parser.add_argument("--timeout", type=int, default=90, help="timeout per subprocess in seconds")
    parser.add_argument("--epoch", type=int, help="optional SOURCE_DATE_EPOCH used for repeat builds")
    parser.add_argument("--keep-bbl", action="store_true", help="preserve an explicitly supplied .bbl")
    args = parser.parse_args()
    try:
        report = build(args)
    except (ValueError, OSError) as exc:
        parser.exit(2, f"texbuild: {exc}\n")
    print(json.dumps({
        "status": report["status"], "engine": report["engine"], "pdf": report["pdf"],
        "diagnostics": [row["kind"] for row in report["diagnostics"]],
    }))
    return 0 if report["status"] in ("built", "needs_review") else 1


if __name__ == "__main__":
    raise SystemExit(main())
