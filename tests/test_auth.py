from io import StringIO
from threading import Event

import pytest

from petitplanet_zero.auth.config import load_login
from petitplanet_zero.auth.mock import MockClient, _log, create_simulation
from petitplanet_zero.auth.policy import load_policy
from petitplanet_zero.auth.recovery import AuthFrame, LoginRecovery, RecoveryPolicy, Screen
from petitplanet_zero.fsm import State
from petitplanet_zero.input.control import Action, ControlledInput, Field, Target
from petitplanet_zero.main import _run


def _settings():
    return load_login(stream=StringIO(
        "AUTO_LOGIN_ENABLED=true\nPETITPLANET_ACCOUNT=dummy\nPETITPLANET_PASSWORD='mock ${secret}'\n"
    ))


def _flow(initial=Screen.AUTH_REQUIRED, outcomes=(Screen.SUCCESS,), *, attempts=2):
    stop = Event()
    client = MockClient(stop, initial, outcomes)
    recovery = LoginRecovery(_settings(), ControlledInput(client, stop),
                             RecoveryPolicy(max_attempts=attempts, cooldown=4, form_timeout=3, response_timeout=3))
    return client, recovery


def _until(client, recovery, state, now=0.0):
    for _ in range(100):
        event = recovery.tick(client.frame(), now)
        if event and event.state == state:
            return event
    pytest.fail(f"Did not reach {state}")


def test_dotenv_only_reads_local_opt_in(tmp_path, monkeypatch):
    monkeypatch.setenv("AUTO_LOGIN_ENABLED", "true")
    monkeypatch.setenv("PETITPLANET_ACCOUNT", "process-credential")
    monkeypatch.setenv("secret", "never-interpolate")
    path = tmp_path / ".env"
    assert load_login(path).status == "missing"
    path.write_text("PETITPLANET_PASSWORD=fixture\n", encoding="utf-8")
    assert load_login(path).status == "disabled"
    for value, expected in (("true", "incomplete"), ("1", "invalid_switch"), ("false", "disabled")):
        path.write_text(f"AUTO_LOGIN_ENABLED={value}\nPETITPLANET_PASSWORD=fixture\n", encoding="utf-8")
        assert load_login(path).status == expected
    assert _settings().password == "mock ${secret}"
    assert "mock" not in repr(_settings()) and "dummy" not in repr(_settings())


@pytest.mark.parametrize("initial,demand", [(Screen.AUTH_REQUIRED, State.AUTH_REQUIRED),
                                             (Screen.SESSION_EXPIRED, State.SESSION_EXPIRED)])
def test_startup_and_expiration_submit_once_and_require_positive_result(initial, demand, caplog):
    client, recovery = _flow(initial)
    assert recovery.tick(client.frame(), 0).state == demand
    _until(client, recovery, State.AUTHENTICATING)
    assert client.submissions == 1
    assert recovery.tick(AuthFrame(Screen.SAFE, client.target, True), 1) is None
    assert recovery.sensitive
    event = _until(client, recovery, State.AUTH_SUCCESS, now=2)
    assert event.notify
    with caplog.at_level("INFO"):
        _log(event)
    assert "notification state=AUTH_SUCCESS" in caplog.text
    assert "dummy" not in caplog.text and "mock ${secret}" not in caplog.text
    assert recovery.tick(client.frame(), 2).state == State.IDLE
    assert not recovery.sensitive
    assert client.submissions == 1


def test_disabled_credentials_only_notify_and_keep_monitoring():
    client = MockClient(Event(), Screen.AUTH_REQUIRED, ())
    recovery = LoginRecovery(load_login(stream=StringIO("AUTO_LOGIN_ENABLED=false")),
                             ControlledInput(client, client.stopped))
    event = recovery.tick(client.frame(), 0)
    assert event.reason == "manual_login" and event.notify
    for _ in range(30):
        assert recovery.tick(client.frame(), 0) is None
    assert not client.actions and recovery.sensitive
    assert recovery.tick(AuthFrame(Screen.SAFE, client.target, True), 0).state == State.IDLE
    assert not recovery.sensitive


@pytest.mark.parametrize("change", ("focus", "window", "field", "form"))
def test_revalidates_every_input_step(change):
    client, recovery = _flow()
    _until(client, recovery, State.CREDENTIAL_INPUT)
    recovery.tick(client.frame(), 0)
    assert client.actions == [(Action.FOCUS, Field.ACCOUNT)]
    if change == "focus":
        client.foreground = False
    elif change == "window":
        client.target = Target(1, (1, 0, 800, 600))
    elif change == "field":
        client.focus = Field.PASSWORD
    else:
        client.screen = Screen.UNKNOWN
    event = recovery.tick(client.frame(), 1)
    assert event.state == State.MANUAL_REQUIRED and event.notify
    assert len(client.actions) == 1 and recovery.sensitive
    client.foreground, client.screen = True, Screen.LOGIN_FORM
    assert recovery.tick(client.frame(), 2) is None
    assert len(client.actions) == 1
    assert recovery.resume().state == State.IDLE


@pytest.mark.parametrize("screen,state", [(Screen.CAPTCHA, State.CAPTCHA_REQUIRED),
                                           (Screen.MFA, State.MFA_REQUIRED),
                                           (Screen.RATE_LIMIT, State.RATE_LIMIT),
                                           (Screen.BAD_PASSWORD, State.MANUAL_REQUIRED),
                                           (Screen.SECURITY_WARNING, State.MANUAL_REQUIRED)])
def test_manual_intervention_blocks_pending_input(screen, state):
    client, recovery = _flow()
    _until(client, recovery, State.CREDENTIAL_INPUT)
    event = recovery.tick(AuthFrame(screen, client.target, True), 0)
    assert event.state == state and event.notify
    assert recovery.tick(client.frame(), 100) is None
    assert not client.actions


def test_temporary_failure_then_timeout_respect_cooldown_and_limit():
    client, recovery = _flow(outcomes=(Screen.TEMPORARY_FAILURE, Screen.WAITING))
    _until(client, recovery, State.AUTHENTICATING)
    assert _until(client, recovery, State.AUTH_FAILED, 1).reason == "temporary_failure"
    assert recovery.tick(client.frame(), 2).state == State.AUTH_COOLDOWN
    assert recovery.cooldown_remaining(2) == 3
    dispatched = len(client.actions)
    assert recovery.tick(client.frame(), 4) is None
    assert len(client.actions) == dispatched
    assert recovery.tick(client.frame(), 5).state == State.LOGIN_FORM
    assert recovery.cooldown_remaining(5) is None
    _until(client, recovery, State.AUTHENTICATING, 5)
    assert client.submissions == 2
    assert recovery.tick(client.frame(), 7) is None
    assert recovery.tick(client.frame(), 8).reason == "authentication_deadline"
    assert recovery.tick(client.frame(), 8).reason == "attempt_limit"
    assert client.submissions == 2


def test_general_policy_yaml_validates_retry_and_cooldown(tmp_path):
    path = tmp_path / "login.yaml"
    path.write_text("max_attempts: 1\ncooldown_seconds: 0.75\n", encoding="utf-8")
    assert load_policy(path) == RecoveryPolicy(max_attempts=1, cooldown=0.75)
    path.write_text("max_attempts: 0\ncooldown_seconds: 5\n", encoding="utf-8")
    with pytest.raises(ValueError, match="max_attempts"):
        load_policy(path)
    path.write_text("cooldown_seconds: .inf\n", encoding="utf-8")
    with pytest.raises(ValueError, match="finite"):
        load_policy(path)


def test_unknown_form_deadline_stays_passive():
    client, recovery = _flow()
    assert recovery.tick(client.frame(), 0).state == State.AUTH_REQUIRED
    unknown = AuthFrame(Screen.UNKNOWN, client.target, True)
    assert recovery.tick(unknown, 2) is None
    assert recovery.tick(unknown, 3).reason == "form_unconfirmed"
    assert recovery.tick(client.frame(), 4) is None
    assert not client.actions


def test_input_error_drops_pending_steps_without_logging_exception_text(monkeypatch, caplog):
    client, recovery = _flow()
    _until(client, recovery, State.CREDENTIAL_INPUT)

    def fail_dispatch(_):
        raise RuntimeError("private-input-content")

    monkeypatch.setattr(client, "dispatch", fail_dispatch)
    event = recovery.tick(client.frame(), 0)
    assert event.state == State.MANUAL_REQUIRED and event.reason == "input_error"
    with caplog.at_level("INFO"):
        _log(event)
    assert "notification state=MANUAL_REQUIRED" in caplog.text
    assert "private-input-content" not in caplog.text
    assert recovery.tick(client.frame(), 1) is None
    assert not client.actions


@pytest.mark.parametrize("phase", (State.CREDENTIAL_INPUT, State.AUTH_COOLDOWN))
def test_stop_cancels_input_and_cooldown_but_keeps_privacy_latched(phase):
    client, recovery = _flow(outcomes=(Screen.TEMPORARY_FAILURE, Screen.SUCCESS))
    _until(client, recovery, phase)
    dispatched = len(client.actions)
    client.stopped.set()
    assert recovery.tick(client.frame(), 500).state == State.STOPPED
    assert recovery.resume() is None
    assert recovery.tick(AuthFrame(Screen.UNKNOWN, None, False), 501) is None
    assert recovery.tick(AuthFrame(Screen.SAFE, client.target, False), 502) is None
    assert recovery.sensitive and len(client.actions) == dispatched
    assert recovery.tick(AuthFrame(Screen.SAFE, client.target, True), 503) is None
    assert not recovery.sensitive and len(client.actions) == dispatched


def test_monitor_stops_before_next_attempt():
    stop = Event()
    stop.set()

    class MonitorThatMustNotRun:
        def sample(self, **_):
            pytest.fail("stop had already been requested")

    assert _run(MonitorThatMustNotRun(), 0.1, None, stopped=stop) == 0


def test_emergency_signal_blocks_pending_login_submit_before_gui_handles_stop():
    emergency, stopped = Event(), Event()
    client, recovery = create_simulation("startup", stopped, RecoveryPolicy(), emergency=emergency)
    _until(client, recovery, State.CREDENTIAL_INPUT)
    for _ in range(100):
        recovery.tick(client.frame(), 0)
        if client.focus == Field.SUBMIT:
            break
    assert client.focus == Field.SUBMIT and client.submissions == 0
    emergency.set()
    assert not stopped.is_set()
    assert recovery.tick(client.frame(), 0).state == State.STOPPED
    emergency.clear()
    assert stopped.is_set() and client.submissions == 0
