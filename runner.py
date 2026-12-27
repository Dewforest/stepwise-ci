"""Reproducible, isolated CI failures and a read-only log adapter."""
from dataclasses import asdict, dataclass
from datetime import datetime, timezone
import json
from pathlib import Path
import re
import subprocess
import sys
import tempfile

from ci import Step

# Reproduce small build errors with the Python standard library. Only these
# literal programs are ever run. Imported logs are treated strictly as data.
JOBS = [
    ("Bundle the wheel", "import stepwise_absent_package", "ModuleNotFoundError"),
    ("Load the manifest", "import json; json.loads('{broken')", "JSONDecodeError"),
    ("Check release totals", "assert 17 * 24 == 407, 'unexpected shipment total'", "AssertionError"),
    ("Resolve an artifact", "open('artifacts/wheel.whl', 'rb')", "FileNotFoundError"),
    ("Calculate coverage", "covered, measured = 12, 0; print(covered / measured)", "ZeroDivisionError"),
    ("Read deploy settings", "config = {'version': '4.2'}; print(config['region'])", "KeyError"),
    ("Render a status badge", "print('covered: ' + 75)", "TypeError"),
    ("Load a version tag", "int('v3.0.1')", "ValueError"),
]

# Frozen after the first eight cases. Run separately to check transfer.
HOLDOUT = [
    ("Read the changelog", "bytes([255]).decode('utf-8')", "UnicodeDecodeError"),
    ("Choose a target", "targets = []; print(targets[0])", "IndexError"),
    ("Set the timeout", "import math; math.exp(1000)", "OverflowError"),
    ("Load environment", "print(release_environment)", "NameError"),
    ("Load an optional plugin", "from pathlib import MissingAdapter", "ImportError"),
    ("Prepare the output", "from pathlib import Path; Path('reports').mkdir()", "FileExistsError"),
    ("Read a report", "open('reports', 'rb')", "IsADirectoryError"),
    ("Read an option", "getattr(None, 'active')", "AttributeError"),
]

PREPARE = """
import sys
from pathlib import Path
from hashlib import sha256
Path('reports').mkdir()
for index in range(int(sys.argv[1])):
    content = ('artifact-' + str(index)).encode()
    report = Path('reports') / f'part-{index:02d}.bin'
    report.write_bytes(content)
    if report.read_bytes() != content:
        raise RuntimeError('round trip failed')
    print('verified', report.name, sha256(content).hexdigest()[:8])
"""
ARCHIVE = """
from pathlib import Path
from zipfile import ZipFile, ZIP_DEFLATED
import sys
with ZipFile('reports.zip', 'w', ZIP_DEFLATED) as archive:
    for report in sorted(Path('reports').glob('*.bin')):
        archive.write(report)
        if sys.argv[1] == 'verbose':
            print('archived', report.name, report.stat().st_size, 'bytes')
with ZipFile('reports.zip') as archive:
    if archive.testzip() is not None:
        raise RuntimeError('corrupt archive')
    print('verified', len(archive.namelist()), 'archive entries')
"""


@dataclass(frozen=True)
class Build:
    run: str
    title: str
    cleanup: str
    steps: list[Step]
    expected: str = ""


def launch(name, program, cwd, *args):
    result = subprocess.run(
        [sys.executable, "-I", "-B", "-c", program, *args],
        cwd=cwd, env={"LANG": "C", "LC_ALL": "C"}, timeout=8, text=True,
        stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
    )
    clean = result.stdout.replace(sys.base_prefix + "/", "<python>/")
    return Step(name, result.returncode, clean.splitlines())


def numbered(steps):
    number = 0
    for step in steps:
        for text in step.lines:
            number += 1
            yield step.exit_code, f"L{number:02d} {text}"


def log_view(steps, policy):
    lines = list(numbered(steps))
    if policy == "full":
        chosen = lines
    elif policy == "tail":
        chosen = lines[-12:]
    elif policy == "failed":
        chosen = [(code, line) for code, line in lines if code != 0]
    else:
        raise ValueError(policy)
    return "\n".join(line for _, line in chosen)


def run_jobs(jobs=JOBS, first=210):
    builds = []
    for i, (title, program, exception) in enumerate(jobs):
        with tempfile.TemporaryDirectory(prefix="stepwise-") as cwd:
            setup = launch("prepare", PREPARE, cwd, str(12 + 5 * i % 19))
            failure = launch("build", program, cwd)
            if setup.exit_code != 0 or failure.exit_code == 0:
                raise ValueError(f"Build did not fail as designed: {title}")
            for j, mode in enumerate(("quiet", "verbose")):
                cleanup = launch("archive", ARCHIVE, cwd, mode)
                if cleanup.exit_code:
                    raise ValueError("Post-job archive failed")
                steps = [setup, failure, cleanup]
                # The oracle gets the expected exception from the fixture
                # definition and locates it in the unfiltered process output.
                hits = [line.split()[0] for code, line in numbered(steps)
                        if code and re.search(rf"\b{exception}:", line)]
                if len(hits) != 1:
                    raise ValueError(f"Expected a unique {exception} on {title}")
                builds.append(Build(str(first + 2 * i + j), title, mode, steps, f"{exception} {hits[0]}"))
    return builds


def save_capture(builds, path):
    payload = {
        "created": datetime.now(timezone.utc).isoformat(),
        "python": sys.version.split()[0],
        "description": "One real failed subprocess per pair, same setup, two archive verbosity levels.",
        "builds": [asdict(b) for b in builds],
    }
    path.write_text(json.dumps(payload, indent=2) + "\n")


def import_log(file):
    """Read a raw log as one failed step, or read an explicit per-step export."""
    if file.stat().st_size > 1_000_000:
        raise ValueError("Provide a CI log under 1 MB")
    text = file.read_text(encoding="utf-8")
    if file.suffix != ".json":
        if not text.strip():
            raise ValueError("Empty CI log")
        return [Step("input", 1, text.splitlines())]
    document = json.loads(text)
    steps = []
    for item in document["steps"]:
        if type(item["exit_code"]) is not int or not isinstance(item["lines"], list) or not all(
            isinstance(line, str) and "\n" not in line and "\r" not in line for line in item["lines"]
        ):
            raise ValueError("Expected an integer exit_code and an array of single-line strings")
        steps.append(Step(item["name"], item["exit_code"], item["lines"]))
    if not steps:
        raise ValueError("Empty CI steps")
    return steps


def diagnose(log):
    return (
        "Read the Python build output. Find the exception class and its line number. "
        "Output only the exception type, a space, then its exact L number. "
        "Example: RuntimeError L08. When no exception appears, answer unknown.\n\n"
        f"Build output:\n{log}\n\nReply with exception type and line number."
    )


def parse_ref(text):
    """The visible '#' marker is optional, but the build ID must be exact."""
    m = re.fullmatch(r"#?([0-9]{3})", text)
    return m[1] if m else None


def verified(answer, log):
    """Require an exact class at the start of the cited source line. No oracle."""
    m = re.fullmatch(r"((?:\w+\.)*[A-Za-z_]\w*(?:Error|Exception)) (L[0-9]+)", answer)
    if not m:
        return False
    exc, ref = m.groups()
    return any(re.match(rf"^{ref} (?:\w+\.)*{re.escape(exc)}:", line) for line in log.splitlines())
