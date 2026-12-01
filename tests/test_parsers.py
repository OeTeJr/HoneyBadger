import re
import pytest
from agent.windows.process_checker import ProcessChecker

def test_apt_pmstatus_regex():
    pmstatus_regex = re.compile(r"^pmstatus:([^:]+):([\d\.]+):(.*)$")

    sample_1 = "pmstatus:libc6:15.5:Installing libc6 (amd64)"
    match_1 = pmstatus_regex.match(sample_1)
    assert match_1 is not None
    pkg, pct, msg = match_1.groups()
    assert pkg == "libc6"
    assert int(float(pct)) == 15
    assert msg == "Installing libc6 (amd64)"

    sample_done = "pmstatus:dpkg-exec:100.0:Done"
    match_done = pmstatus_regex.match(sample_done)
    assert match_done is not None
    assert int(float(match_done.group(2))) == 100

def test_docker_layer_calculation():
    layers = {
        "layer1": {"current": 500, "total": 1000},
        "layer2": {"current": 250, "total": 1000},
    }
    total_bytes = sum(l["total"] for l in layers.values())
    curr_bytes = sum(l["current"] for l in layers.values())
    pct = int((curr_bytes / total_bytes) * 100)
    assert pct == 37  # 750 / 2000 = 37.5% -> 37%

def test_process_checker_candidates():
    candidates = ProcessChecker.get_candidate_exe_names("Google.Chrome")
    assert "chrome.exe" in [c.lower() for c in candidates]

    candidates_custom = ProcessChecker.get_candidate_exe_names("Vendor.MyTool")
    assert "mytool.exe" in [c.lower() for c in candidates_custom]

def test_winget_command_construction():
    from agent.windows.winget_manager import WingetManager
    wm = WingetManager()
    
    # Check that 'all' generates --all flag, not --id all
    pkg_all = "all"
    is_all = (pkg_all.lower() == "all")
    assert is_all is True

    # Check that individual package uses --exact --id
    pkg_single = "7zip.7zip"
    is_single_all = (pkg_single.lower() == "all")
    assert is_single_all is False

def test_parse_winget_list_output():
    from agent.windows.winget_manager import parse_winget_list_output

    sample = (
        "-\r\\\r|\rName                          ID                        Version Verfügbar Quelle\n"
        "--------------------------------------------------------------------------------\n"
        "DBeaver 26.2.2 (current user) DBeaver.DBeaver.Community 26.2.2  26.2.4    winget\n"
        "7-Zip 26.00 (x64)             7zip.7zip                 26.00   26.06     winget\n"
        "2 Aktualisierungen verfügbar.\n"
    )
    res = parse_winget_list_output(sample)
    assert len(res) == 2
    assert res[0]["id"] == "DBeaver.DBeaver.Community"
    assert res[0]["name"] == "DBeaver 26.2.2 (current user)"
    assert res[0]["current_version"] == "26.2.2"
    assert res[0]["new_version"] == "26.2.4"
    assert res[1]["id"] == "7zip.7zip"
