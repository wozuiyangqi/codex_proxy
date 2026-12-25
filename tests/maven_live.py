"""Opt-in macOS smoke test. All Maven builds use a synthetic, temporary project."""

import asyncio
import tempfile
from pathlib import Path

from swarm import maven, workspace
from tests.test_features import web as web
from tests.test_mysql import mysql as mysql  # noqa: F401


def write(path, text):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text)


def project(root):
    plugins = "".join(
        f"<plugin><artifactId>maven-{name}-plugin</artifactId><version>{version}</version></plugin>"
        for name, version in {
            "clean": "3.2.0",
            "resources": "3.3.1",
            "compiler": "3.13.0",
            "surefire": "3.5.4",
            "jar": "3.4.2",
        }.items()
    )
    write(
        root / "pom.xml",
        f"""<project><modelVersion>4.0.0</modelVersion>
<groupId>demo</groupId><artifactId>root</artifactId><version>1</version><packaging>pom</packaging>
<modules><module>app</module><module>core</module></modules>
<properties><maven.compiler.release>11</maven.compiler.release></properties>
<build><plugins>{plugins}</plugins></build></project>""",
    )
    for name in ("app", "core"):
        deps = (
            (
                "<dependency><groupId>demo</groupId><artifactId>core</artifactId>"
                "<version>1</version></dependency>"
            )
            if name == "app"
            else ""
        )
        write(
            root / name / "pom.xml",
            f"""<project><modelVersion>4.0.0</modelVersion>
<parent><groupId>demo</groupId><artifactId>root</artifactId><version>1</version></parent>
<artifactId>{name}</artifactId><dependencies>{deps}
<dependency><groupId>junit</groupId><artifactId>junit</artifactId><version>4.13.2</version>
<scope>test</scope></dependency></dependencies></project>""",
        )
        klass = name.title()
        value = "Core.value()" if name == "app" else "42"
        write(
            root / name / f"src/main/java/demo/{klass}.java",
            f"package demo; public class {klass} {{public static int value() {{return {value};}}}}",
        )
        write(
            root / name / f"src/test/java/demo/{klass}Test.java",
            f"package demo; public class {klass}Test {{@org.junit.Test public void testValue() "
            f"{{org.junit.Assert.assertEquals(42, {klass}.value());}}}}",
        )
    return workspace.identify(str(root))


async def smoke():
    with tempfile.TemporaryDirectory(prefix="gptbot-reactor-") as tmp:
        root = await asyncio.to_thread(Path(tmp).resolve)
        binding = project(root)
        for module in [*maven.plan(binding), None]:
            result = await maven.verify(binding, maven.Grant(mode="verify"), module)
            print(module, result.detail, flush=True)
            assert result.ok
        assert not (root / "app/target").exists()
        path = root / "app/src/test/java/demo/AppTest.java"
        original = await asyncio.to_thread(path.read_text)
        await asyncio.to_thread(
            path.write_text,
            original.replace("@org.junit.Test", "@org.junit.Ignore @org.junit.Test"),
        )
        ignored = await maven.verify(binding, maven.Grant(mode="verify"), "app")
        print("ignored test:", ignored.detail, flush=True)
        assert not ignored.ok and "跳过" in ignored.detail


if __name__ == "__main__":
    asyncio.run(smoke())


def exercise(web, root, monkeypatch, edits, *, change=False):
    """Use real mvn, storage and write tools. Only the Codex responses are simulated."""
    import time

    from swarm import engine
    from tests.test_unattended import Developer, bind, start

    class Repair(Developer):
        async def turn(self, tid, prompt, effort=None, **kw):
            n = len(self.inputs)
            self.inputs.append(prompt)
            turn = f"turn-{n}"
            path, content = edits[n]
            self.tool(tid, turn, "read_file", path=path, offset=0)
            self.tool(tid, turn, "write_file", path=path, content=content)
            self.say(tid, turn, "已修改当前模块")
            return turn

    agent = Repair()
    monkeypatch.setattr(engine, "Codex", lambda: agent)
    mid = bind(web, root)
    start(web, mid, maven_change=change).raise_for_status()
    c, url = web
    for _ in range(900):
        room = c.get(url).json()
        if not room["busy"]:
            break
        time.sleep(0.2)
    assert not room["busy"], "unattended build did not finish"
    status = room["messages"][1]
    print(status["content"])
    assert status["status"] == "done"
    assert len(agent.answers) == 2 * len(edits) and all(fut.result()[2] for fut in agent.answers)
    assert not list(root.rglob("target"))
    return status, agent.inputs


def test_compilation_and_assertion_repaired_in_sequence(web, tmp_path, monkeypatch):
    root = tmp_path / "java"
    project(root)
    paths = ["core/src/main/java/demo/Core.java", "app/src/main/java/demo/App.java"]
    original = [(root / p).read_text() for p in paths]
    write(root / paths[0], original[0].replace("42", "unknownName"))
    write(root / paths[1], original[1].replace("Core.value()", "41"))
    status, prompts = exercise(web, root, monkeypatch, list(zip(paths, original, strict=True)))
    assert len(prompts) == 2 and "unknownName" in prompts[0] and "AppTest" in prompts[1]
    assert [s["status"] for s in status["steps"]] == ["failed", "done", "failed", "done", "done"]
    assert [(root / p).read_text() for p in paths] == original


def test_spring_boot_refactor_repairs_response_regression(web, tmp_path, monkeypatch):
    root = tmp_path / "orders"
    write(
        root / "pom.xml",
        """<project xmlns="http://maven.apache.org/POM/4.0.0">
<modelVersion>4.0.0</modelVersion>
<parent><groupId>org.springframework.boot</groupId><artifactId>spring-boot-starter-parent</artifactId>
<version>3.4.1</version><relativePath/></parent>
<groupId>demo</groupId><artifactId>orders</artifactId><version>1.0</version>
<properties><java.version>17</java.version></properties>
<dependencies>
<dependency><groupId>org.springframework.boot</groupId>
<artifactId>spring-boot-starter-web</artifactId></dependency>
<dependency><groupId>org.springframework.boot</groupId>
<artifactId>spring-boot-starter-test</artifactId><scope>test</scope></dependency>
</dependencies>
</project>""",
    )
    path = "src/main/java/demo/Orders.java"
    controller = """package demo;
import org.springframework.web.bind.annotation.*;
import java.util.Map;
@RestController public class Orders {
    @GetMapping("/orders/{id}") public Map<String, String> get(@PathVariable("id") String id) {
        return Map.of("id", id, "status", "READY");
    }
}"""
    write(root / path, controller)
    test = root / "src/test/java/demo/OrdersTest.java"
    contract = """package demo;
import org.junit.jupiter.api.Test;
import static org.springframework.test.web.servlet.request.MockMvcRequestBuilders.*;
import static org.springframework.test.web.servlet.result.MockMvcResultMatchers.*;
import static org.springframework.test.web.servlet.setup.MockMvcBuilders.*;
public class OrdersTest {
    @Test public void contract() throws Exception {
        standaloneSetup(new Orders()).build().perform(get("/orders/123"))
            .andExpect(status().isOk()).andExpect(jsonPath("$.id").value("123"))
            .andExpect(jsonPath("$.status").value("READY"));
    }
}"""
    write(test, contract)
    revised = controller.replace("return Map.of", "var order = Map.of").replace(
        '"READY");', '"READY");\n        return order;'
    )
    edits = [(path, revised.replace("READY", "CANCELLED")), (path, revised)]
    status, prompts = exercise(web, root, monkeypatch, edits, change=True)
    assert len(prompts) == 2 and "READY" in prompts[1] and "CANCELLED" in prompts[1]
    assert [s["status"] for s in status["steps"]] == ["failed", "done"]
    assert status["steps"][0]["recovered"]
    assert (root / path).read_text() == revised and test.read_text() == contract
