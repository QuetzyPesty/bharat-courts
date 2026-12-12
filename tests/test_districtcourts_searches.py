"""District Courts: the portal's other searches (advocate, filing no., FIR, Act, case type),
court-group parsing, and the establishment guard. Synthetic fixtures; respx mocks."""

import json
from pathlib import Path

import pytest
import respx
from httpx import Response

from bharat_courts.captcha.base import CaptchaSolver
from bharat_courts.config import BharatCourtsConfig
from bharat_courts.districtcourts import endpoints
from bharat_courts.districtcourts.client import DistrictCourtClient
from bharat_courts.districtcourts.endpoints import BASE_URL, CAPTCHA_IMAGE_URL
from bharat_courts.districtcourts.parser import parse_case_status_html

FIXTURES = Path(__file__).parent / "fixtures"
ADV_HTML = (FIXTURES / "districtcourts_advocate_search.html").read_text()
LOC = {"state_code": "3", "dist_code": "20", "court_complex_code": "1030135@3@Y", "est_code": "3"}


class Solver(CaptchaSolver):
    async def solve(self, image_bytes: bytes) -> str:
        return "abc123"


def _ajax(**kw):
    return Response(200, text=json.dumps({"status": 1, "app_token": "t", **kw}))


def _mock_base():
    respx.get(url__startswith=BASE_URL).mock(return_value=Response(200, text="<html></html>"))
    respx.get(url__startswith=CAPTCHA_IMAGE_URL).mock(return_value=Response(200, content=b"img"))
    respx.post(url__regex=r".*getCaptcha").mock(return_value=_ajax(div_captcha="<img>"))
    respx.post(url__regex=r".*set_data").mock(return_value=_ajax())


def _client():
    return DistrictCourtClient(
        config=BharatCourtsConfig(request_delay=0, timeout=5, max_retries=1),
        captcha_solver=Solver(),
    )


def _form(route) -> dict:
    from urllib.parse import parse_qs

    return {k: v[0] for k, v in parse_qs(route.calls.last.request.content.decode()).items()}


def test_parser_reads_every_table_court_and_advocate():
    rows = parse_case_status_html(ADV_HTML)
    assert [r.case_number for r in rows] == ["O.S./7875/2024", "Misc/13/2026", "O.S./12/2025"]
    assert rows[0].court_name == "PRL. CITY CIVIL AND SESSIONS JUDGE"
    assert rows[2].court_name == "I ADDL. CITY CIVIL JUDGE"
    assert rows[0].advocate == "C EXAMPLE ADVOCATE"
    assert rows[0].cnr_number == "KABC010286022024"
    assert (rows[1].petitioner, rows[1].respondent) == ("ASHA EXAMPLE", "DEEPA TEST")


def test_parser_live_format_unchanged():
    html = (FIXTURES / "districtcourts_case_status_live.html").read_text()
    rows = parse_case_status_html(html)
    assert rows and all(r.advocate == "" for r in rows)


@pytest.mark.parametrize(
    "value, needs", [("1030135@3@Y", True), ("1080010@2,3,4@N", False), ("1080010", False)]
)
def test_needs_establishment(value, needs):
    assert DistrictCourtClient.needs_establishment(value) is needs


@pytest.mark.asyncio
@pytest.mark.parametrize("est", ["", "0"])
async def test_search_without_required_establishment_is_refused(est):
    # The portal answers these with "Connection to server failed" (reads like an outage).
    async with _client() as c:
        with pytest.raises(ValueError, match="needs an establishment"):
            await c.case_status_by_party(**{**LOC, "est_code": est}, party_name="Asha", year="2024")
        with pytest.raises(ValueError, match="needs an establishment"):
            await c.case_status_by_advocate(**{**LOC, "est_code": est}, advocate_name="Example")


@pytest.mark.asyncio
async def test_advocate_by_name_posts_the_portal_form():
    with respx.mock:
        _mock_base()
        route = respx.post(url__regex=r".*submitAdvName").mock(
            return_value=_ajax(adv_data=ADV_HTML)
        )
        async with _client() as c:
            rows = await c.case_status_by_advocate(
                **LOC, advocate_name="Example", status_filter="Both"
            )
    f = _form(route)
    assert f["radAdvt"] == "1" and f["advocate_name"] == "Example" and f["case_status"] == "Both"
    assert (
        f["court_complex_code"] == "1030135"
        and f["est_code"] == "3"
        and f["adv_captcha_code"] == "abc123"
    )
    assert len(rows) == 3


@pytest.mark.asyncio
async def test_advocate_bar_number_and_cause_list_modes():
    with respx.mock:
        _mock_base()
        route = respx.post(url__regex=r".*submitAdvName").mock(
            return_value=_ajax(adv_data=ADV_HTML)
        )
        async with _client() as c:
            await c.case_status_by_advocate(**LOC, bar_state="KAR", bar_code="1", bar_year="2001")
            assert _form(route)["radAdvt"] == "2"
            await c.case_status_by_advocate(
                **LOC, bar_state="KAR", bar_code="1", bar_year="2001", list_date="04-12-2026"
            )
            f = _form(route)
            assert f["radAdvt"] == "3" and f["caselist_date"] == "04-12-2026"


@pytest.mark.asyncio
async def test_advocate_input_checks():
    async with _client() as c:
        with pytest.raises(ValueError, match="three letters"):
            await c.case_status_by_advocate(**LOC, advocate_name="Ab")
        with pytest.raises(ValueError, match="bar registration"):
            await c.case_status_by_advocate(**LOC, advocate_name="Example", list_date="04-12-2026")


@pytest.mark.asyncio
async def test_record_not_found_is_empty():
    with respx.mock:
        _mock_base()
        respx.post(url__regex=r".*submitAdvName").mock(
            return_value=_ajax(adv_data="<div id='nodata'>Record not found</div>")
        )
        async with _client() as c:
            assert await c.case_status_by_advocate(**LOC, advocate_name="Example") == []


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "method, action, key, kwargs, expect",
    [
        (
            "case_status_by_filing_number",
            "submitFillingNo",
            "filing_data",
            {"case_type": "52^3", "filing_number": "100", "year": "2024"},
            {"filing_no": "100", "filyear": "2024", "case_type": "52^3"},
        ),
        (
            "case_status_by_fir",
            "submitFirNo",
            "case_data",
            {"police_station": "53-16443015", "fir_number": "7", "year": "2024"},
            {"police_st_code": "53", "uniform_code": "16443015", "fir_no": "7", "firyear": "2024"},
        ),
        (
            "case_status_by_act",
            "submitAct",
            "act_data",
            {"act_code": "110", "section": "9"},
            {"actcode": "110", "under_sec": "9"},
        ),
        (
            "case_status_by_case_type",
            "submit_case_type",
            "case_data",
            {"case_type": "52^3", "year": "2024"},
            {"case_type_1": "52^3", "search_year": "2024"},
        ),
    ],
)
async def test_other_searches(method, action, key, kwargs, expect):
    with respx.mock:
        _mock_base()
        route = respx.post(url__regex=rf".*casestatus/{action}").mock(
            return_value=_ajax(**{key: ADV_HTML})
        )
        async with _client() as c:
            rows = await getattr(c, method)(**LOC, **kwargs)
    assert len(rows) == 3
    f = _form(route)
    for k, v in expect.items():
        assert f[k] == v


@pytest.mark.asyncio
async def test_police_stations_and_acts_lists():
    with respx.mock:
        _mock_base()
        respx.post(url__regex=r".*fillPoliceStation").mock(
            return_value=_ajax(
                police_station_list="<option value=''>Select</option>"
                "<option value='53-16443015'>CUBBON PARK PS 53</option>"
            )
        )
        acts = respx.post(url__regex=r".*fillActType").mock(
            return_value=_ajax(
                act_list="<option value=''>Select Act Type</option>"
                "<option value=110>CODE OF CIVIL PROCEDURE</option>"
            )
        )
        async with _client() as c:
            assert await c.list_police_stations("3", "20", "1030134@2@Y", "2") == {
                "53-16443015": "CUBBON PARK PS 53"
            }
            assert await c.list_acts("3", "20", "1030135@3@Y", "3", search="Code") == {
                "110": "CODE OF CIVIL PROCEDURE"
            }
    assert "search_act=Code" in acts.calls.last.request.content.decode()


def test_advocate_form_rejects_unknown_mode():
    with pytest.raises(ValueError):
        endpoints.advocate_search_form(
            state_code="3", dist_code="20", court_complex_code="1", mode="x", captcha="c"
        )


FIR_HTML = (
    "<table id='dispTable'><thead><tr><th>Sr No</th><th>Case Type/Case Number/Case Year</th>"
    "<th>FIR Number/Year</th><th>Petitioner Name versus Respondent Name</th><th>View</th></tr>"
    "</thead><tbody><tr><th colspan='3'>CHIEF METROPOLITAN MAGISTRATE COURT</th></tr>"
    "<tr><td>1</td><td>C.C./24817/2024</td><td>0106/2024</td>"
    "<td>STATE BY EXAMPLE PS<br>Vs</br>A N OTHER</td><td><a href='#' onClick=\"viewHistory("
    "1,'KABC030433562024',2,'','CScaseNumber',2,20,1030134,'CSfir')\">View</a></td></tr>"
    "</tbody></table>"
)


def test_parser_fir_table_columns_by_header():
    (row,) = parse_case_status_html(FIR_HTML)
    assert (row.petitioner, row.respondent) == ("STATE BY EXAMPLE PS", "A N OTHER")
    assert row.fir_number == "0106/2024" and row.advocate == ""
    assert row.court_name == "CHIEF METROPOLITAN MAGISTRATE COURT"
    assert row.cnr_number == "KABC030433562024"


CAUSE_LIST_HTML = (
    "<table id='dispTable'><thead><tr><th>Sr No</th><th>Cases</th><th>Party Name</th>"
    "<th>Advocate Name</th></tr></thead><tbody>"
    "<tr><td colspan=4 id='case_type_lable'><hr></td></tr>"
    "<tr><td colspan='6'>SUMMONS</td></tr><td colspan='6'></td>"
    "<tr><td>1</td><td><a class='someclass' href='#' onClick=\"viewHistory('204900004122026',"
    "'KABC010093962026',3,'','CLcauselist',3,20,1030135,'CauseList')\">View</a>Misc/412/2026"
    "<br/><br>Next hearing date:-&nbsp;14-01-2027</td><td>ASHA EXAMPLE<br/>versus<br/>"
    "BHARAT SAMPLE</td><td>C EXAMPLE<br/><br/></td></tr>"
    "<tr><td colspan='6'>EVIDENCE</td></tr><td colspan='6'></td>"
    "<tr><td>2</td><td><a href='#' onClick=\"viewHistory('2052','KABC010071832014',3,'',"
    "'CLcauselist',3,20,1030135,'CauseList')\">View</a>O.S./5334/2014<br/><br>Next hearing "
    "date:-&nbsp;07-01-2027</td><td>DEEPA TEST<br/>Versus<br/>STATE</td><td>E EXAMPLE</td></tr>"
    "</tbody></table>"
)


def test_cause_list_live_format():
    from bharat_courts.districtcourts.parser import parse_cause_list_html

    a, b = parse_cause_list_html(CAUSE_LIST_HTML)
    assert (a.serial_number, a.case_number, a.case_type) == (1, "Misc/412/2026", "Misc")
    assert (a.petitioner, a.respondent, a.advocate_petitioner) == (
        "ASHA EXAMPLE",
        "BHARAT SAMPLE",
        "C EXAMPLE",
    )
    assert (a.cnr_number, a.purpose) == ("KABC010093962026", "SUMMONS")
    assert (b.case_number, b.purpose, b.respondent) == ("O.S./5334/2014", "EVIDENCE", "STATE")


@pytest.mark.asyncio
async def test_cause_list_reads_case_data_key():
    with respx.mock:
        _mock_base()
        respx.post(url__regex=r".*submitCauseList").mock(
            return_value=_ajax(case_data=CAUSE_LIST_HTML)
        )
        async with _client() as c:
            rows = await c.cause_list(
                **LOC, court_no="3^1", court_name="1-CCH-1", causelist_date="03-12-2026"
            )
    assert [r.case_number for r in rows] == ["Misc/412/2026", "O.S./5334/2014"]


def test_option_tags_skip_disabled_headings():
    from bharat_courts.districtcourts.parser import parse_option_tags

    html = (
        "<option value='' >Select Court  Name</option>"
        "<option value='D' disabled >PRL. CITY CIVIL AND SESSIONS JUDGE</option>"
        "<option value=3^1>1-Sri A-CCH-1</option><option value=3^10>10-Sri B-CCH2</option>"
    )
    assert parse_option_tags(html) == {"3^1": "1-Sri A-CCH-1", "3^10": "10-Sri B-CCH2"}
