"""The per-test `world` is a copy of one session build; it must equal a fresh build and stay private to its test."""

import subprocess

from doubleagent.github.fixtures import build


def files(root):
    return {str(path.relative_to(root)): path.read_bytes() for path in sorted(root.rglob("*")) if path.is_file() and "/git/" not in str(path)}


def refs(root):
    return subprocess.run(["git", "--git-dir", str(root / "git/acme/widgets.git"), "for-each-ref", "--format=%(objectname) %(refname)"], capture_output=True, check=True, text=True).stdout


def test_a_copied_world_equals_a_fresh_build(world, tmp_path, tmp_path_factory):
    fresh_root = tmp_path_factory.mktemp("fresh")
    fresh = build(fresh_root)
    assert world == fresh
    assert files(tmp_path) == files(fresh_root)
    assert refs(tmp_path) == refs(fresh_root)


def test_a_test_that_mutates_its_world_leaves_the_template_alone(world, tmp_path, world_template):
    root, template = world_template
    before = (dict(template), refs(root))
    world["repos"]["acme/widgets"]["pulls"].clear()
    for blob in (tmp_path / "objects").iterdir():
        blob.write_bytes(b"changed")
    subprocess.run(["git", "--git-dir", str(tmp_path / "git/acme/widgets.git"), "update-ref", "-d", "refs/heads/main"], check=True)
    assert (dict(template), refs(root)) == before
    assert template["repos"]["acme/widgets"]["pulls"]
