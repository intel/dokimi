# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""Pytest configuration."""

import itertools
import os
import sys
from pathlib import Path

# litellm downloads its model price map from GitHub on import unless told to use the copy
# it ships. With the download, cost assertions depend on upstream pricing edits and every
# test run needs the network. Set before anything imports litellm.
os.environ.setdefault("LITELLM_LOCAL_MODEL_COST_MAP", "True")
# Reaches xdist workers (one process has numpy loaded already, by pytest-randomly). On 8 busy cores, OpenBLAS
# threads took test_the_interval_excludes_zero_exactly_when_p_is_below_005 to 27 s under xdist, one thread 3 s.
os.environ.setdefault("OPENBLAS_NUM_THREADS", "1")

# Imported here, where the warning filter is active, so a third-party import-time warning fails the session
# once under its own name instead of the first test that imports litellm (#1035).
import litellm  # noqa: E402
import pytest

pytest_plugins = ["tests.outcomes.plugin"]

# Eval-task files under test, not tests: their test_*.py are the verifiers of copied tasks.
collect_ignore_glob = ["fixtures/task_formats/*"]

# Add project root to path
sys.path.insert(0, str(Path(__file__).parent.parent))

# Not test_*.py, so pytest would not rewrite the asserts in these helpers; rewrite them, so a failure names the call.
pytest.register_assert_rewrite("tests.failed_call_helpers")


@pytest.fixture(scope="session", autouse=True)
def _git_config_of_the_session(tmp_path_factory):
    """Tests commit to scratch repositories with the identity of a config of their own, not of the machine they run on:
    a runner whose user has no name makes ``git commit`` fail, and a developer's global config can change the outcome.
    Background maintenance is off: since git 2.5x a commit leaves a detached ``git maintenance`` holding
    ``.git/objects/maintenance.lock``, which a test that copies or removes the repository then trips over."""
    config = tmp_path_factory.mktemp("gitconfig") / "gitconfig"
    config.write_text("[user]\n\tname = dokimi-tests\n\temail = dokimi-tests@example.com\n"
                      "[maintenance]\n\tauto = false\n[gc]\n\tauto = 0\n", encoding="utf-8")
    with pytest.MonkeyPatch.context() as patch:
        patch.setenv("GIT_CONFIG_GLOBAL", str(config))
        yield


# A body token no other fixture or source file contains, so an assertion that the skill text
# reached a prompt cannot pass on some incidental substring.
DEMO_SKILL_MARKER = "demo_marker()"


@pytest.fixture
def demo_skill(tmp_path: Path) -> Path:
    """A minimal on-disk skill directory: ``<tmp>/demo-skill/SKILL.md``.

    The framework loads skills by path, so tests about arm naming, context assembly and
    telemetry need *a* skill, not a particular product's skill. The directory name is what
    :func:`load_skill` derives the arm name from, hence ``skill:demo-skill``.
    """
    d = tmp_path / "demo-skill"
    d.mkdir()
    (d / "SKILL.md").write_text(
        "---\n"
        "name: demo-skill\n"
        "description: A minimal skill used as a test fixture.\n"
        "---\n"
        "# Demo skill\n\n"
        f"Call {DEMO_SKILL_MARKER} before answering.\n",
        encoding="utf-8",
    )
    return d


@pytest.fixture
def fake_llm():
    """Every :class:`dokimi.llm.LLM` without its own adapter answers from this script.

    The seam for LLM calls in tests: push replies (text, a ``Reply``, or an exception
    to raise) and read back ``fake_llm.requests`` / ``fake_llm.prompts``. An unscripted
    call fails the test, so nothing reaches a provider.
    """
    from dokimi import llm

    fake = llm.FakeAdapter()
    with llm.use_adapter(fake):
        yield fake


@pytest.fixture
def provider_calls(monkeypatch):
    """Records every provider call a path makes and answers it (``tests/provider_calls.py``).

    The ``dokimi.llm`` adapter seam and the validator's embeddings client both write
    to one ledger, ``provider_calls.calls``. A request that skips the seam and calls
    litellm directly fails the test. The response cache is off (a test turns it on
    with ``DOKIMI_RESPONSE_CACHE``) and retry backoff does not sleep; the delays
    land in ``provider_calls.sleeps``.
    """
    import time
    from types import SimpleNamespace

    from dokimi import caching, llm
    from tests.provider_calls import FakeOpenAI, ProviderCalls

    ledger = ProviderCalls()

    def bypass(*_a, **_kw):
        message = "a provider call bypassed the dokimi.llm adapter"
        ledger.bypasses.append(message)
        raise AssertionError(message)

    monkeypatch.setattr(litellm, "completion", bypass)
    monkeypatch.setattr(litellm, "embedding", bypass)
    monkeypatch.setattr(
        "dokimi.questions.validator.OpenAI", lambda **kw: FakeOpenAI(ledger, **kw), raising=False
    )
    # Only llm.py's own sleep is swapped: patching ``time.sleep`` would swallow every sleeper.
    monkeypatch.setattr(llm, "time", SimpleNamespace(time=time.time, sleep=ledger.sleeps.append))
    monkeypatch.delenv(caching.RESPONSE_CACHE_ENV, raising=False)
    with llm.use_adapter(ledger):
        yield ledger
    assert not ledger.bypasses, ledger.bypasses


_RUNS_ROOTS = itertools.count()


@pytest.fixture(autouse=True)
def _runs_root_of_the_test(tmp_path_factory, monkeypatch):
    """A run directory made by default goes under a runs root of the test's own, not the checkout's results/
    (docs/run-directories.md); a test of the default root removes the variable."""
    monkeypatch.setenv("DOKIMI_RUNS_DIR", str(tmp_path_factory.getbasetemp() / f"runs-{next(_RUNS_ROOTS)}"))


# A judge reply that scores every criterion 80 (the eval score tests and the answers that were judged by it).
JUDGE_REPLY_80 = ('{"reasoning":"r","correctness":80,"completeness":80,"specificity":80,'
                  '"code_quality":80,"actionability":80,"aggregate":80}')


@pytest.fixture
def judge_calls(monkeypatch):
    """Records each litellm completion request the judge sends and answers it with ``JUDGE_REPLY_80``."""
    from types import SimpleNamespace

    sent = []

    def completion(**kw):
        sent.append(kw)
        return SimpleNamespace(choices=[SimpleNamespace(message=SimpleNamespace(content=JUDGE_REPLY_80))],
                               usage=None)

    monkeypatch.setattr(litellm, "completion", completion)
    return sent


@pytest.fixture(autouse=True)
def _no_sign_in_preflight(monkeypatch):
    """A fake harness counts its runs: the sign-in preflight call is off unless a test turns it on
    (tests/test_sign_in_preflight.py removes the variable)."""
    monkeypatch.setenv("DOKIMI_NO_PREFLIGHT", "1")


_HOST_FINGERPRINTS: dict[tuple[str | None, ...], dict] = {}


@pytest.fixture(autouse=True)
def _host_fingerprint_once(monkeypatch):
    """A batch's host fingerprint (``dokimi.repos.host.collect``) is collected once per process: it runs about six
    ``--version`` commands, ~0.1 s on every ``repo run`` of a test, and this machine answers the same each time (#1596).

    Kept per what the collectors read from the environment (PATH for ``which``, the proxy variables). A call with
    a :class:`Probe` (a fake host) runs the real function, and a test that patches ``collect`` itself replaces this;
    :mod:`dokimi.repos.host_fingerprint` is not patched, so its own tests see the real collectors. A test of the
    collectors through ``probe_host`` (one that patches ``COLLECTORS``, say) must pass a Probe or patch
    ``dokimi.repos.host.collect`` itself: without a Probe it gets the snapshot.
    """
    import copy

    from dokimi.repos import host, host_fingerprint

    real = host_fingerprint.collect

    def collect(probe=None):
        if probe is not None:
            return real(probe)
        key = tuple(os.environ.get(name) for name in ("PATH", *host_fingerprint.PROXY_VARS))
        if key in _HOST_FINGERPRINTS:
            return copy.deepcopy(_HOST_FINGERPRINTS[key])
        facts = real()
        if not any("error" in value for value in facts["collectors"].values()):  # a transient failure is not kept
            _HOST_FINGERPRINTS[key] = copy.deepcopy(facts)
        return facts

    monkeypatch.setattr(host, "collect", collect)
