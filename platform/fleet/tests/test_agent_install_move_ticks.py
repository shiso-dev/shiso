from pathlib import Path

SCRIPT = (Path(__file__).parents[1] / "agents" / "scripts" / "install.sh").read_text()


def test_the_record_of_the_ticks_counts_as_allowed_and_is_set_aside():
    allowed = SCRIPT.split("allowed_before() {")[1].split("\n}")[0]
    assert '"$CONF_DIR/lines.json"' in allowed
    aside = SCRIPT.split("set_aside() {")[1].split("\n}")[0]
    assert "for name in helper.toml probe-targets jobs lines.json; do" in aside
