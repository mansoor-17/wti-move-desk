"""The setup command's text handling. Never touches the real .env or the real login."""

import pytest

from gateway import setup, token

URL = "postgresql://me:pw@localhost:5433/wti"


def test_new_keys_fit_together_and_are_kept_next_time():
    have = {"DATABASE_URL": URL}
    new = setup.new_values(have)
    assert set(new) == {"RUN_TOKEN_PRIVATE_KEY", "RUN_TOKEN_PUBLIC_KEY", "GATEWAY_DB_PASSWORD",
                        "GATEWAY_DATABASE_URL"}  # fmt: skip
    token.public_key(new["RUN_TOKEN_PUBLIC_KEY"])
    assert new["GATEWAY_DATABASE_URL"].endswith("@localhost:5433/wti")
    assert "me:pw" not in new["GATEWAY_DATABASE_URL"]
    assert setup.new_values(have | new) == {}


def test_other_lines_are_left_alone():
    before = "# mine\nFRED_API_KEY=abc\nRUN_TOKEN_PUBLIC_KEY=\n"
    after = setup._write(before, {"RUN_TOKEN_PUBLIC_KEY": "x+/=", "GATEWAY_DB_PASSWORD": "y"})
    expected = "# mine\nFRED_API_KEY=abc\nRUN_TOKEN_PUBLIC_KEY=x+/=\nGATEWAY_DB_PASSWORD=y\n"
    assert after == expected


def test_a_stopped_database_gives_a_plain_message_and_changes_nothing(tmp_path, monkeypatch):
    env = tmp_path / ".env"
    before = "DATABASE_URL=postgresql://me:pw@127.0.0.1:1/wti\n"  # nothing listens on port 1
    env.write_text(before)
    monkeypatch.setattr(setup, "ENV", env)
    with pytest.raises(SystemExit) as stopped:
        setup.main()
    assert "make up" in str(stopped.value) and "pw" not in str(stopped.value)
    assert env.read_text() == before


@pytest.mark.parametrize("url", ["postgresql://me:s3cret%zz@localhost/wti", "postgres:me:s3cret@x"])
def test_a_mistyped_address_never_prints_the_password(tmp_path, monkeypatch, url):
    env = tmp_path / ".env"
    monkeypatch.setattr(setup, "ENV", env)
    done = (
        "RUN_TOKEN_PRIVATE_KEY=" + "A" * 43 + "=\nGATEWAY_DB_PASSWORD=x\nGATEWAY_DATABASE_URL=y\n"
    )
    for rest in ("", done):  # fails while making the settings, or only when connecting
        env.write_text(f"DATABASE_URL={url}\n{rest}")
        with pytest.raises(SystemExit) as stopped:
            setup.main()
        assert "not a valid address" in str(stopped.value) and "s3cret" not in str(stopped.value)
