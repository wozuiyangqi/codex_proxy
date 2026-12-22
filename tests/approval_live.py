"""macOS-only smoke test for fixed, reviewed test commands on a private project copy."""

import tempfile
from pathlib import Path

from swarm.workspace import identify, run_test

with tempfile.TemporaryDirectory(prefix="swarm-isolation-") as root:
    project = Path(root).resolve() / "sample"
    project.mkdir()
    (project / "before.txt").write_text("unchanged")
    (project / ".hidden").write_text("filtered")
    (project / "test_sample.py").write_text("""import unittest
from pathlib import Path
class Sample(unittest.TestCase):
    def test_file(self):
        self.assertFalse(Path('.hidden').exists())
        Path('before.txt').write_text('test only')
        self.assertTrue(Path('before.txt').read_text()=='test only')
        print('PY_PASS')
        print('x'*250000)
""")
    (project / "sample.test.js").write_text("""const {test}=require('node:test')
const fs=require('node:fs')
const assert=require('node:assert/strict')
test('staged copy',()=>{
assert.equal(fs.existsSync('.hidden'),false)
fs.writeFileSync('before.txt','test only')
assert.equal(fs.readFileSync('before.txt','utf8'),'test only')
console.log('JS_PASS')
})
""")
    results = []
    for runner, keyword in (
        ("unittest", "PY_PASS"),
        ("node", "JS_PASS"),
        ("compileall", "退出码 0"),
    ):
        code, output = run_test(dict(project=identify(str(project)), runner=runner))
        print(runner, code, keyword, "present:", keyword in output, "retained:", len(output))
        if runner == "unittest":
            assert "仅展示前 16 KiB" in output and len(output) < 16500
        assert (project / "before.txt").read_text() == "unchanged"
        assert not (project / "__pycache__").exists()
        results.append(code == 0 and keyword in output)
    assert all(results)
    (project / "bad.py").write_text("def broken(\n")
    code, output = run_test(dict(project=identify(str(project)), runner="compileall"))
    assert code and "bad.py" in output
    print("isolated compilation failed on invalid syntax as expected")
