from petitplanet_zero import privileges


def test_desktop_relaunch_requests_admin_and_preserves_arguments(monkeypatch):
    launches = []
    monkeypatch.setattr(privileges, "_is_admin", lambda: False)
    monkeypatch.setattr(privileges, "_shell_execute", lambda *args: launches.append(args) or 33)

    assert privileges.elevate_desktop(["--exe", r"C:\Program Files\PetitPlanet.exe"], relaunched=False) == 0
    assert len(launches) == 1
    _, operation, executable, arguments, directory, show = launches[0]
    assert operation == "runas"
    assert executable == privileges.sys.executable
    assert arguments == r'-m petitplanet_zero.gui --elevation-relaunch --exe "C:\Program Files\PetitPlanet.exe"'
    assert directory == str(privileges.Path.cwd())
    assert show == 1


def test_desktop_does_not_retry_failed_elevation_or_relaunch_an_admin(monkeypatch):
    launch_count = []
    monkeypatch.setattr(privileges, "_is_admin", lambda: False)
    monkeypatch.setattr(privileges, "_shell_execute", lambda *args: launch_count.append(args) or 5)
    assert privileges.elevate_desktop([], relaunched=False) == 1
    assert privileges.elevate_desktop([], relaunched=True) == 1
    monkeypatch.setattr(privileges, "_is_admin", lambda: True)
    assert privileges.elevate_desktop([], relaunched=False) is None
    assert len(launch_count) == 1
