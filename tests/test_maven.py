"""Real POMs and Surefire reports, with no dependence on a developer's repository."""

import pytest

from swarm import maven, workspace


def pom(base, name, *, modules=(), deps=(), extra=""):
    base.mkdir(exist_ok=True, parents=True)
    packaging = "pom" if modules else "jar"
    items = "".join(f"<module>{x}</module>" for x in modules)
    dependencies = "".join(
        f"<dependency><groupId>example</groupId><artifactId>{x}</artifactId></dependency>"
        for x in deps
    )
    (base / "pom.xml").write_text(
        '<project xmlns="http://maven.apache.org/POM/4.0.0"><modelVersion>4.0.0</modelVersion>'
        f"<groupId>example</groupId><artifactId>{name}</artifactId><version>1</version>"
        f"<packaging>{packaging}</packaging><modules>{items}</modules>"
        f"<dependencies>{dependencies}</dependencies>{extra}</project>"
    )


def reactor(root):
    pom(root, "root", modules=["app", "components"])
    pom(root / "app", "app", deps=["base"])
    pom(root / "components", "components", modules=["core"])
    pom(root / "components/core", "base")
    return workspace.identify(str(root))


def report(
    root,
    module=".",
    *,
    kind="surefire",
    counts='tests="1" failures="0" errors="0" skipped="0"',
    body="<testcase/>",
):
    target = root / module / "target" / f"{kind}-reports"
    target.mkdir(parents=True, exist_ok=True)
    path = target / "TEST-Sample.xml"
    path.write_text(f"<testsuite {counts}>{body}</testsuite>")
    return path


def test_plan_nested_reactor_in_dependency_order_and_single_module(tmp_path):
    project = reactor(tmp_path)
    assert maven.plan(project) == ["components/core", "app"]
    assert maven.plan(workspace.identify(str(tmp_path / "app"))) == ["."]


@pytest.mark.parametrize(
    "bad", ["../outside", "-pl", "a,b", "a:evil", "/usr", ".", "a/../app", "app\n-x"]
)
def test_reactor_refuses_paths_and_cli_options(tmp_path, bad):
    pom(tmp_path, "test", modules=[bad])
    with pytest.raises(ValueError):
        maven.plan(workspace.identify(str(tmp_path)))


@pytest.mark.parametrize(
    "extra",
    [
        "<properties><skipTests>true</skipTests></properties>",
        "<properties><maven.test.skip>TRUE</maven.test.skip></properties>",
        "<configuration><skipITs>true</skipITs></configuration>",
        "<configuration><testFailureIgnore>true</testFailureIgnore></configuration>",
        "<build><plugins><plugin><artifactId>maven-surefire-plugin</artifactId>"
        "<configuration><skip>true</skip></configuration></plugin></plugins></build>",
    ],
)
def test_skip_switches_block_plan(tmp_path, extra):
    pom(tmp_path, "test", extra=extra)
    with pytest.raises(ValueError, match="跳过|忽略"):
        maven.plan(workspace.identify(str(tmp_path)))


def test_fixed_verify_builds_required_dependencies(tmp_path):
    args = maven.arguments("components/core")
    assert args[-2:] == ["clean", "verify"]
    assert args[args.index("-pl") + 1] == "components/core"
    assert "-am" in args and "-DskipTests=false" in args and "-Dmaven.test.skip=false" in args
    assert "-DskipITs=false" in args and "-Dmaven.test.failure.ignore=false" in args
    assert "-pl" not in maven.arguments(None)
    for bad in ("-DskipTests", "app -fn", "app,core", "../app", "app;ls"):
        with pytest.raises(ValueError):
            maven.arguments(bad)


def test_verdict_needs_passing_evidence_for_each_module(tmp_path):
    report(tmp_path, "app")
    assert not maven.verdict(tmp_path, ["app", "core"], 0, "BUILD SUCCESS").ok
    report(tmp_path, "core")
    report(tmp_path, "app", kind="failsafe")
    result = maven.verdict(tmp_path, ["app", "core"], 0, "log")
    assert result.ok and result.tests == 3
    assert not maven.verdict(tmp_path, ["app"], 1, "BUILD SUCCESS").ok
    assert not maven.verdict(tmp_path, ["app"], 0, "[INFO] Tests are skipped.").ok


def test_long_log_cannot_hide_skipped_integration_tests(tmp_path):
    report(tmp_path)
    log = "[INFO] Tests are skipped.\n" + "x" * 30000 + "\nBUILD SUCCESS"
    result = maven.verdict(tmp_path, ["."], 0, log)
    assert not result.ok and not result.repairable and "跳过" in result.detail


def test_skipped_dependency_is_not_accepted_as_passing_module(tmp_path):
    report(tmp_path, "app")
    report(tmp_path, "core", body="<testcase><skipped/></testcase>")
    result = maven.verdict(tmp_path, ["app"], 0, "ok", reactor=["app", "core"])
    assert not result.ok and result.module == "core"


@pytest.mark.parametrize(
    "body",
    [
        "<testcase><skipped/></testcase>",
        "<testcase><failure/></testcase>",
        "<testcase><error/></testcase>",
        "",
        "<bad>",
    ],
)
def test_zero_exit_code_never_overrides_failure_or_skip(tmp_path, body):
    report(tmp_path, body=body)
    assert not maven.verdict(tmp_path, ["."], 0, "ok").ok


def test_no_stale_or_symlinked_test_evidence(tmp_path):
    project = reactor(tmp_path / "original")
    report(tmp_path / "original", "app")
    (tmp_path / "original/.env").write_text("must stay private")
    copy = tmp_path / "copy"
    copy.mkdir()
    maven.snapshot(project, copy)
    assert not (copy / "app/target").exists() and not (copy / ".env").exists()
    (copy / "app/target").symlink_to(tmp_path / "original/app/target")
    assert not maven.verdict(copy, ["app"], 0, "ok").ok


def test_private_logs_do_not_reach_codex_or_chat(tmp_path):
    raw = f"password=redacted-me\nAuthorization: Bearer very-private\n{tmp_path}/src/Main.java:3"
    result = maven.verdict(tmp_path, ["."], 1, raw)
    assert "Main.java:3" in result.detail
    assert "redacted-me" not in result.detail and "very-private" not in result.detail
    assert str(tmp_path) not in result.detail


def test_repair_limits_writes_to_current_production_sources():
    maven.check_write("app", "app/src/main/java/com/demo/Main.java")
    maven.check_write(".", "src/main/kotlin/org/demo/App.kt")
    for path in (
        "app/pom.xml",
        "app/src/test/java/RealTest.java",
        "app/target/a",
        "other/src/main/java/X.java",
        "app/src/main/java/../../test/Fake.java",
        "app/src/main/java/com/demo/Main.class",
        "app/src/main/resources/application.yml",
    ):
        with pytest.raises(ValueError):
            maven.check_write("app", path)


def test_failed_module_for_full_reactor_from_maven_coordinates(tmp_path):
    project = reactor(tmp_path)
    failure = "[ERROR] Failed to execute goal plugin:test (default-test) on project base: There are test failures."
    assert maven.failed_module(project, maven.plan(project), failure) == "components/core"
    assert not maven.failed_module(project, maven.plan(project), "unrelated logs")


def test_failsafe_summary_cannot_hide_skips(tmp_path):
    report(tmp_path)
    summary = tmp_path / "target/failsafe-reports/failsafe-summary.xml"
    summary.parent.mkdir()
    summary.write_text(
        "<failsafe-summary><completed>4</completed><skipped>4</skipped></failsafe-summary>"
    )
    assert not maven.verdict(tmp_path, ["."], 0, "BUILD SUCCESS").ok
