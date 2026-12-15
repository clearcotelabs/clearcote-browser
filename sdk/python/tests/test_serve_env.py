"""serve(inherit_env=False, env=..., license_fallback=False): what an embedding application keeps in its own
environment (API keys, another user's licence) does not reach the browser serve() starts.

Hermetic: the browser process is a stand-in that records the environment it was given, and the "engine" is a
small file. Mirrors sdk/node/test/serve-env.test.ts.
"""
import os

import pytest

import clearcote
from clearcote import _childenv, _offline, _warnings
from clearcote import _personaenv as P

SECRET = "sk-test-not-for-the-browser"


def fake_engine(tmp_path):
    p = tmp_path / "engine" / "chrome"
    p.parent.mkdir(exist_ok=True)
    p.write_bytes(b"\x7fELF\x00--remote-debugging-port\x00")
    return str(p)


@pytest.fixture(autouse=True)
def _clean(monkeypatch, tmp_path):
    home = tmp_path / "home"
    home.mkdir()
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("USERPROFILE", str(home))
    for var in ("CLEARCOTE_LICENSE_KEY", "CLEARCOTE_OFFLINE_KEY", "CLEARCOTE_RUN_TOKEN", "CLEARCOTE_RUN_TOKEN_FILE",
                "CLEARCOTE_NO_WARN", P.OPT_OUT_ENV, P.ENV_VAR, "CLEARCOTE_CLOUD", "CLEARCOTE_DOCKER",
                "CLEARCOTE_BINARY", "CLEARCOTE_BROWSER_VERSION"):
        monkeypatch.delenv(var, raising=False)
    monkeypatch.setenv("OPENAI_API_KEY", SECRET)
    monkeypatch.setenv("LANG", "en_US.UTF-8")
    monkeypatch.setenv("LC_ALL", "en_US.UTF-8")
    yield
    _warnings._seen_notes.clear()


@pytest.fixture
def served(monkeypatch, tmp_path):
    """serve() up to a stand-in browser process: the environment it was started with."""
    import clearcote._geometry as _geometry
    import clearcote._serve as _serve
    monkeypatch.setattr(_geometry, "fit_served_window", lambda *a, **k: None)
    monkeypatch.setattr(_serve.urllib.request, "urlopen", lambda *a, **k: None)  # the endpoint is "up"
    envs = []

    class Proc:
        pid = 4242

        def __init__(self, cmd, env=None, **_kw):
            envs.append(env)

        def poll(self):
            return None

        def terminate(self):
            pass

        def kill(self):
            pass

        def wait(self, timeout=None):
            return 0

    monkeypatch.setattr(_serve.subprocess, "Popen", Proc)

    def run(**kwargs):
        kwargs.setdefault("quiet", True)
        clearcote.serve(executable_path=fake_engine(tmp_path), user_data_dir=str(tmp_path / "udd"), **kwargs).close()
        return envs[-1]
    return run


# -- inherit_env / env --------------------------------------------------------------------------------

def test_the_browser_inherits_the_whole_environment_by_default(served):
    env = served()
    assert env["OPENAI_API_KEY"] == SECRET


def test_inherit_env_false_passes_only_what_a_browser_needs(served):
    env = served(inherit_env=False)
    assert "OPENAI_API_KEY" not in env
    assert env["LANG"] == "en_US.UTF-8" and env["LC_ALL"] == "en_US.UTF-8"
    assert env["PATH"] == os.environ["PATH"]
    assert all(_childenv.is_browser_env_name(k) or k.startswith("CLEARCOTE_") for k in env)


def test_the_callers_env_is_added_last(served):
    env = served(inherit_env=False, env={"HTTPS_PROXY": "http://proxy:3128", "LANG": "de_DE.UTF-8"})
    assert env["HTTPS_PROXY"] == "http://proxy:3128"
    assert env["LANG"] == "de_DE.UTF-8"
    assert "OPENAI_API_KEY" not in env


@pytest.mark.parametrize("bad", [{"inherit_env": "no"}, {"inherit_env": 0}, {"env": {"A": 1}}, {"env": ["A=1"]}])
def test_bad_values_are_refused_before_anything_starts(served, bad):
    with pytest.raises(TypeError):
        served(**bad)


def test_browser_env_matches_windows_names_without_case():
    env = _childenv.browser_env({"SystemRoot": r"C:\Windows", "Path": r"C:\bin", "AWS_SECRET_ACCESS_KEY": "x",
                                 "XDG_RUNTIME_DIR": "/run/user/1000", "MESA_LOADER_DRIVER_OVERRIDE": "llvmpipe"})
    assert env == {"SystemRoot": r"C:\Windows", "Path": r"C:\bin", "XDG_RUNTIME_DIR": "/run/user/1000",
                   "MESA_LOADER_DRIVER_OVERRIDE": "llvmpipe"}


# -- license_fallback ---------------------------------------------------------------------------------

@pytest.fixture
def leases(monkeypatch):
    """acquire_lease stand-in: the keys a launch asked a lease for."""
    asked = []

    class Lease:
        token = None

        def stop(self):
            pass

        def bind_launch(self):
            return None

    def acquire(license_key=None, **_kw):
        asked.append(clearcote.resolve_license_key(license_key))
        return Lease()
    monkeypatch.setattr(clearcote, "acquire_lease", acquire)
    return asked


def _key_everywhere(monkeypatch, tmp_path):
    monkeypatch.setenv("CLEARCOTE_LICENSE_KEY", "cc_lic_from_the_environment")
    d = tmp_path / "home" / ".clearcote"
    d.mkdir(parents=True, exist_ok=True)
    (d / "license.key").write_text("cc_lic_from_the_file")


def test_a_missing_key_falls_back_to_the_environment_by_default(leases, monkeypatch, tmp_path):
    _key_everywhere(monkeypatch, tmp_path)
    kwargs = {}
    clearcote._acquire_lease_from_kwargs(kwargs)
    assert leases == ["cc_lic_from_the_environment"]
    assert kwargs["_cc_pro"][0] == "cc_lic_from_the_environment"


def test_license_fallback_false_ignores_the_environment_and_the_file(leases, monkeypatch, tmp_path):
    _key_everywhere(monkeypatch, tmp_path)
    kwargs = {"license_fallback": False, "license_through_proxy": True}
    assert clearcote._acquire_lease_from_kwargs(kwargs) is None
    assert leases == []  # no lease asked for: free mode
    assert kwargs == {"_cc_pro": None, "_cc_lease": None}


def test_license_fallback_false_still_uses_the_key_passed_in(leases, monkeypatch, tmp_path):
    _key_everywhere(monkeypatch, tmp_path)
    kwargs = {"license_fallback": False, "license_key": " cc_lic_passed_in "}
    clearcote._acquire_lease_from_kwargs(kwargs)
    assert leases == ["cc_lic_passed_in"]
    assert kwargs["_cc_pro"][0] == "cc_lic_passed_in"


def test_license_fallback_false_ignores_an_offline_key_in_the_environment(leases, monkeypatch, tmp_path):
    monkeypatch.setenv("CLEARCOTE_OFFLINE_KEY", str(tmp_path / "offline.key"))
    monkeypatch.setattr(_offline, "offline_lease", lambda *a, **k: pytest.fail("offline key read"))
    assert clearcote._acquire_lease_from_kwargs({"license_fallback": False}) is None


def test_license_fallback_must_be_a_bool():
    with pytest.raises(TypeError):
        clearcote._acquire_lease_from_kwargs({"license_fallback": "no"})


def test_the_nested_host_probe_honours_license_fallback(monkeypatch, tmp_path):
    _key_everywhere(monkeypatch, tmp_path)
    kwargs = {"license_fallback": False}
    clearcote._adopt_license_kwargs(kwargs, None)
    assert kwargs == {"_cc_pro": None}


def test_serve_with_license_fallback_false_drops_an_inherited_run_token(served, leases, monkeypatch, tmp_path):
    _key_everywhere(monkeypatch, tmp_path)
    monkeypatch.setenv("CLEARCOTE_RUN_TOKEN", "a-token-from-another-launch")
    env = served(license_fallback=False)
    assert leases == []
    assert "CLEARCOTE_RUN_TOKEN" not in env
    assert env["OPENAI_API_KEY"] == SECRET  # license_fallback alone leaves the rest of the environment


def test_serve_keeps_an_inherited_run_token_by_default(served, leases, monkeypatch):
    monkeypatch.setenv("CLEARCOTE_RUN_TOKEN", "a-token-from-another-launch")
    assert served()["CLEARCOTE_RUN_TOKEN"] == "a-token-from-another-launch"
