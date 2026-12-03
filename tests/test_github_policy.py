import pytest

from springform.github import POLICY, PolicyError, check

ALLOWED = [
    (["issue", "list"], ["issue", "list"]),
    (
        [
            "issue",
            "list",
            "-s",
            "all",
            "-L",
            "5",
            "--json",
            "number,title",
            "-q",
            ".[]",
        ],
        [
            "issue",
            "list",
            "--state=all",
            "--limit=5",
            "--json=number,title",
            "--jq=.[]",
        ],
    ),
    (["issue", "view", "12", "-c"], ["issue", "view", "12", "--comments"]),
    (
        ["issue", "create", "-t", "Bug", "-F", "-", "-l", "bug"],
        ["issue", "create", "--title=Bug", "--body-file=-", "--label=bug"],
    ),
    (
        ["issue", "comment", "3", "--body-file=-"],
        ["issue", "comment", "3", "--body-file=-"],
    ),
    (
        ["issue", "comment", "3", "-b", "hi there"],
        ["issue", "comment", "3", "--body=hi there"],
    ),
    (
        ["issue", "edit", "3", "4", "--add-label", "x", "--remove-milestone"],
        ["issue", "edit", "3", "4", "--add-label=x", "--remove-milestone"],
    ),
    (
        ["issue", "close", "3", "-r", "not planned", "--duplicate-of", "2"],
        ["issue", "close", "3", "--reason=not planned", "--duplicate-of=2"],
    ),
    (
        ["issue", "reopen", "3", "-c", "again"],
        ["issue", "reopen", "3", "--comment=again"],
    ),
    (["pr", "list", "-H", "feat/x", "-d"], ["pr", "list", "--head=feat/x", "--draft"]),
    (["pr", "view"], ["pr", "view"]),
    (
        ["pr", "view", "feat/x", "--json", "state"],
        ["pr", "view", "feat/x", "--json=state"],
    ),
    (
        ["pr", "create", "-dtTitle", "-F-", "-H", "feat/x", "-B", "main"],
        [
            "pr",
            "create",
            "--draft",
            "--title=Title",
            "--body-file=-",
            "--head=feat/x",
            "--base=main",
        ],
    ),
    (["pr", "comment", "7", "-F", "-"], ["pr", "comment", "7", "--body-file=-"]),
    (
        ["pr", "edit", "7", "--add-reviewer", "a"],
        ["pr", "edit", "7", "--add-reviewer=a"],
    ),
    (
        ["pr", "diff", "7", "--name-only", "--color=never"],
        ["pr", "diff", "7", "--name-only", "--color=never"],
    ),
    (
        ["pr", "checks", "7", "--required", "-q", ".x"],
        ["pr", "checks", "7", "--required", "--jq=.x"],
    ),
    (["pr", "ready", "7", "--undo"], ["pr", "ready", "7", "--undo"]),
    (["pr", "create", "--help"], ["pr", "create", "--help"]),
    (["issue", "create", "-t=x"], ["issue", "create", "--title=x"]),
    # A value that looks like a flag is just a value once canonicalised.
    (["issue", "create", "--title", "-R"], ["issue", "create", "--title=-R"]),
]


@pytest.mark.parametrize(("argv", "canonical"), ALLOWED)
def test_allowed(argv, canonical):
    assert check(argv) == canonical


def test_every_allowed_subcommand_is_covered():
    assert {tuple(a[:2]) for a, _ in ALLOWED} == set(POLICY)
    assert set(POLICY) == {
        *(
            ("issue", s)
            for s in ("list", "view", "create", "comment", "edit", "close", "reopen")
        ),
        *(
            ("pr", s)
            for s in (
                "list",
                "view",
                "create",
                "comment",
                "edit",
                "diff",
                "checks",
                "ready",
            )
        ),
    }


REFUSED = {
    "pr merge": ["pr", "merge", "7"],
    "api": ["api", "repos/o/r"],
    "repo": ["repo", "view"],
    "repo deploy-key": ["repo", "deploy-key", "list"],
    "auth token": ["auth", "token"],
    "secret": ["secret", "list"],
    "extension": ["extension", "install", "x/y"],
    "alias": ["alias", "set", "x", "api"],
    "pr checkout": ["pr", "checkout", "7"],
    "issue delete": ["issue", "delete", "3"],
    "issue alias ls": ["issue", "ls"],
    "empty": [],
    "group only": ["issue"],
    "top-level flag first": ["-R", "o/r", "issue", "list"],
    "--repo": ["issue", "list", "--repo", "other/repo"],
    "--repo=": ["issue", "list", "--repo=other/repo"],
    "-R": ["issue", "list", "-R", "other/repo"],
    "-Rx attached": ["issue", "list", "-Rother/repo"],
    "-R in combined shorts": ["pr", "create", "-dR", "other/repo"],
    "--web": ["issue", "view", "3", "--web"],
    "-w": ["pr", "view", "7", "-w"],
    "-w combined": ["pr", "view", "7", "-cw"],
    "--body-file path": ["issue", "create", "--body-file", "/etc/passwd"],
    "--body-file=path": ["issue", "create", "--body-file=/etc/passwd"],
    "-F path": ["pr", "comment", "7", "-F", "/etc/passwd"],
    "-Fpath attached": ["pr", "comment", "7", "-F/etc/passwd"],
    "-F=path": ["pr", "comment", "7", "-F=/etc/passwd"],
    "--template (issue create)": ["issue", "create", "--template", "bug"],
    "-T (pr create)": ["pr", "create", "-T", "/etc/passwd"],
    "--template (go template)": ["issue", "list", "--template", "{{.}}"],
    "--recover": ["pr", "create", "--recover", "/tmp/x.json"],
    "--editor": ["issue", "create", "-e"],
    "--search (crosses repos)": ["issue", "list", "--search", "repo:other/private"],
    "-S": ["pr", "list", "-S", "x"],
    "--edit-last": ["issue", "comment", "3", "--edit-last", "-b", "x"],
    "--delete-last": ["pr", "comment", "7", "--delete-last", "--yes"],
    "unknown flag": ["issue", "list", "--hostname", "evil"],
    "bool flag with value": ["pr", "create", "--draft=false"],
    "missing value": ["issue", "create", "--title"],
    "after --": ["issue", "view", "--", "-R"],
    "after -- positional": ["pr", "view", "--", "7"],
    "issue url": ["issue", "view", "https://github.com/other/repo/issues/1"],
    "pr url": ["pr", "view", "https://github.com/other/repo/pull/1"],
    "pr owner:branch": ["pr", "view", "other:main"],
    "issue branch name": ["issue", "comment", "main"],
    "issue #n": ["issue", "view", "#3"],
    "issue negative": ["issue", "close", "-3"],
    "lone dash": ["issue", "view", "-"],
    "too many positionals": ["issue", "view", "1", "2"],
    "missing positional": ["issue", "close"],
    "positional on list": ["issue", "list", "open"],
    "head with owner": ["pr", "create", "-H", "other:feat"],
    "head with ..": ["pr", "create", "--head=a..b"],
    "base leading dash": ["pr", "create", "--base=-x"],
    "duplicate-of url": [
        "issue",
        "close",
        "3",
        "--duplicate-of",
        "https://github.com/o/r/issues/1",
    ],
    "limit not a number": ["issue", "list", "-L", "1;rm"],
    "json bad fields": ["issue", "list", "--json", "title body"],
    "color bad": ["pr", "diff", "--color", "rainbow"],
    "NUL": ["issue", "create", "-t", "a\0b"],
    # These need local commits on the host, which the relay has none of.
    "--fill": ["pr", "create", "--fill"],
    "-f": ["pr", "create", "-f"],
    "--fill-first": ["pr", "create", "--fill-first"],
    "--fill-verbose": ["pr", "create", "--fill-verbose"],
    # Long-lived host gh processes (relay load).
    "--watch": ["pr", "checks", "7", "--watch"],
    "--interval": ["pr", "checks", "7", "-i", "5"],
    "--fail-fast": ["pr", "checks", "7", "--fail-fast"],
    "non-string": ["issue", "view", 3],
}


@pytest.mark.parametrize("argv", REFUSED.values(), ids=REFUSED.keys())
def test_refused(argv):
    with pytest.raises(PolicyError):
        check(argv)


def test_refuses_non_list():
    with pytest.raises(PolicyError):
        check("issue list")
