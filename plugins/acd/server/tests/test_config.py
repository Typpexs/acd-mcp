import keyring
import pytest

from acd_mcp import cli
from acd_mcp.config import SERVICE, ConfigProblem, allowed, load

BASE = "https://acd.test/cnx/api"


def test_password_mode_from_variables() -> None:
    configuration = load(
        {"ACD_BASE_URL": BASE, "ACD_USERNAME": "compte", "ACD_PASSWORD": " secret "}
    )
    assert configuration.settings.username == "compte"
    assert configuration.settings.password is not None
    assert configuration.settings.password.get_secret_value() == " secret "
    assert (configuration.allow_writes, configuration.allow_deletes) == (True, False)


def test_unset_plugin_options_mean_not_configured() -> None:
    with pytest.raises(ConfigProblem, match="non configurée"):
        load({"ACD_BASE_URL": "${user_config.base_url}", "ACD_USERNAME": "", "ACD_PASSWORD": ""})


def test_keyring_is_used_when_variables_are_blank() -> None:
    keyring.set_password(SERVICE, "base_url", BASE)
    keyring.set_password(SERVICE, "api_key", "cle-inventee")
    configuration = load({"ACD_API_KEY": "", "ACD_USERNAME": "${user_config.username}"})
    assert configuration.settings.api_key is not None
    assert configuration.settings.api_key.get_secret_value() == "cle-inventee"


def test_variables_never_mix_with_the_keyring() -> None:
    keyring.set_password(SERVICE, "base_url", BASE)
    keyring.set_password(SERVICE, "password", "autre-compte")
    with pytest.raises(ConfigProblem, match="vont ensemble"):
        load({"ACD_USERNAME": "compte"})


def test_two_modes_are_refused() -> None:
    with pytest.raises(ConfigProblem, match="un seul mode"):
        load(
            {
                "ACD_BASE_URL": BASE,
                "ACD_USERNAME": "compte",
                "ACD_PASSWORD": "x",
                "ACD_API_KEY": "y",
            }
        )


def test_bad_address_is_explained_without_the_secret() -> None:
    with pytest.raises(ConfigProblem) as error:
        load({"ACD_BASE_URL": "http://acd.test", "ACD_API_KEY": "cle-inventee"})
    assert "https" in str(error.value)
    assert "cle-inventee" not in str(error.value)


def test_project_env_file_is_ignored(tmp_path: object, monkeypatch: pytest.MonkeyPatch) -> None:
    from pathlib import Path

    path = Path(str(tmp_path))
    (path / ".env").write_text(f"ACD_BASE_URL={BASE}\nACD_API_KEY=cle-du-projet\n")
    monkeypatch.chdir(path)
    with pytest.raises(ConfigProblem, match="non configurée"):
        load({})


@pytest.mark.parametrize(
    ("value", "expected"), [("true", True), ("Oui", True), ("0", False), ("non", False)]
)
def test_flags(value: str, expected: bool) -> None:
    assert allowed({"ACD_ALLOW_WRITES": value, "ACD_ALLOW_DELETES": value}) == (expected, expected)


def test_unreadable_flag_is_refused() -> None:
    with pytest.raises(ConfigProblem):
        allowed({"ACD_ALLOW_DELETES": "peut-être"})


def test_configure_replaces_the_previous_mode(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    keyring.set_password(SERVICE, "username", "ancien")
    keyring.set_password(SERVICE, "password", "ancien")
    answers = iter([BASE, "o"])
    monkeypatch.setattr("builtins.input", lambda _: next(answers))
    monkeypatch.setattr("getpass.getpass", lambda _: "cle-inventee")
    monkeypatch.setattr(cli, "tester", lambda: 0)
    assert cli.configurer() == 0
    assert keyring.get_password(SERVICE, "username") is None
    assert keyring.get_password(SERVICE, "password") is None
    assert keyring.get_password(SERVICE, "api_key") == "cle-inventee"
    assert "cle-inventee" not in capsys.readouterr().out
    assert cli.oublier() == 0
    assert keyring.get_password(SERVICE, "api_key") is None
