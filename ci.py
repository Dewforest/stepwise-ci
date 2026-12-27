"""Six synthetic CI runs. Each fixture has one failed step and a cleanup phase."""
from dataclasses import dataclass


@dataclass(frozen=True)
class Case:
    run: str
    title: str
    job: str
    diagnostic: str
    cleanup: int
    expected: str


PILOT = (
    Case("731", "Publish a wheel", "package", "E14 OSError: [Errno 28] No space left on device", 24, "disk E14"),
    Case("846", "Run account tests", "pytest", "E62 ModuleNotFoundError: No module named 'orjson'", 34, "dependency E62"),
    Case("259", "Push the image", "registry", "E37 HTTP 403 Forbidden: token lacks packages:write", 1, "permission E37"),
    Case("504", "Run the browser suite", "chromium", "E48 TimeoutError: waitForSelector exceeded 30000 ms", 29, "timeout E48"),
    Case("392", "Check the order total", "assertions", "E73 AssertionError: expected 99, received 98", 2, "assertion E73"),
    Case("615", "Ship the preview", "upload", "E29 PermissionError: access denied to bucket preview", 21, "permission E29"),
)

# Separate acceptance set. Freeze the prompt before measuring these runs.
CASES = (
    Case("692", "Bundle a release", "tar", "E36 OSError: No space left on device while writing release.tar", 30, "disk E36"),
    Case("145", "Collect integration tests", "collect", "E87 ModuleNotFoundError: No module named 'requests'", 22, "dependency E87"),
    Case("377", "Upload test coverage", "coverage", "E53 HTTP 403 Forbidden: insufficient permissions", 1, "permission E53"),
    Case("825", "Run smoke tests", "wait", "E17 TimeoutError: waiting for a worker took over 90 seconds", 40, "timeout E17"),
    Case("416", "Verify the response code", "request", "E82 AssertionError: expected 200, received 201", 2, "assertion E82"),
    Case("903", "Deploy staging assets", "deploy", "E66 PermissionError: access denied on staging assets", 18, "permission E66"),
)


@dataclass(frozen=True)
class Step:
    name: str
    exit_code: int
    lines: list[str]


def fixture(case: Case) -> list[Step]:
    return [
        Step("prepare", 0, ["checkout complete", "restore tool cache", "environment ready"]),
        Step("verify", 0, [f"shard {k:02d} | test group passed | results saved to junit/{k:02d}.xml"
                           for k in range(1, 33)]),
        Step(case.job, 1, [f"starting {case.job}", case.diagnostic, "command terminated with exit status 1"]),
        Step("cleanup", 0, [f"compressing artifacts/chunk_{k:02d}.json | checksum verified"
                            for k in range(case.cleanup)] + ["runner released"]),
    ]


def render(steps: list[Step]) -> str:
    return "\n".join(f"--- {s.name} (exit {s.exit_code}) ---\n" + "\n".join(s.lines) for s in steps)


POLICIES = ("full", "tail", "failed")


def read_ci(run: str, policy: str) -> str:
    case = next((c for c in CASES if c.run == run), None)
    if case is None:
        return "Run unavailable"
    steps = fixture(case)
    if policy == "full":
        return render(steps)
    if policy == "tail":
        return "\n".join(render(steps).splitlines()[-12:])
    if policy == "failed":
        return render([s for s in steps if s.exit_code != 0]) or "No failed step"
    raise ValueError(f"Unknown policy {policy}")


def pick_prompt(case: Case) -> str:
    return (
        "You are a CI assistant. Choose the argument of the read_ci(run_id) tool. "
        "Output just the three digits after #, no punctuation or explanation.\n"
        f"Request: Why did build #{case.run} fail? {case.title}."
    )


def diagnose_prompt(log: str) -> str:
    return (
        "Classify a CI failure. An error line starts with E and two digits. "
        "Use one category: disk, dependency, permission, timeout, assertion. "
        "Output only the category, a space, and the exact error ID. "
        "Example: permission E81\n\n"
        f"Build tool output:\n{log}\n\n"
        "Reply with category and error ID, or unknown if no error ID is shown."
    )
