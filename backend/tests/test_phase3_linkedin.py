"""Phase 3 automated tests for permitted LinkedIn manual post URL intake."""

from fastapi.testclient import TestClient

from app.db.sqlite_store import SQLiteStore
from app.main import app
from app.services.sheets_tracker import GoogleSheetsTracker


def test_linkedin_intake_valid_dotnet_post(tmp_path, monkeypatch):
    monkeypatch.setattr("app.main.store", SQLiteStore(str(tmp_path / "li_test.db")))
    monkeypatch.setattr("app.main.sheets_tracker", GoogleSheetsTracker())
    client = TestClient(app)

    payload = {
        "post_url": "https://www.linkedin.com/posts/hr-team_hiring-dotnet-activity-123456",
        "post_text": (
            "Hiring: ASP.NET Core Developer at FinTech Labs in Bengaluru! "
            "2 years experience in C#, ASP.NET Core, SQL Server, REST APIs, Entity Framework. "
            "Immediate joiners preferred. Send resume to careers@fintechlabs.example.com"
        ),
    }
    resp = client.post("/api/linkedin/intake", json=payload)
    assert resp.status_code == 200
    data = resp.json()
    assert data["eligibility"]["decision"] == "ACCEPT"
    assert data["scoring"]["match_score"] > 7.0
    assert data["published_hr_email"] == "careers@fintechlabs.example.com"
    assert data["storage_action"] == "inserted"


def test_linkedin_intake_rejects_java_post(tmp_path, monkeypatch):
    monkeypatch.setattr("app.main.store", SQLiteStore(str(tmp_path / "li_java.db")))
    monkeypatch.setattr("app.main.sheets_tracker", GoogleSheetsTracker())
    client = TestClient(app)

    payload = {
        "post_url": "https://www.linkedin.com/posts/recruiter_java-activity-999",
        "designation": "Java Developer",
        "post_text": "Looking for Java Developer with 2 years experience in Spring Boot and SQL.",
    }
    resp = client.post("/api/linkedin/intake", json=payload)
    assert resp.status_code == 200
    data = resp.json()
    assert data["eligibility"]["decision"] == "REJECT"
    assert data["scoring"] is None


def test_linkedin_intake_rejects_non_linkedin_url():
    client = TestClient(app)
    resp = client.post(
        "/api/linkedin/intake",
        json={"post_url": "https://evil.example.com/post", "post_text": "Hiring .NET Developer 2 years"},
    )
    assert resp.status_code == 400


def test_linkedin_intake_accepts_lnkd_in_short_url(tmp_path, monkeypatch):
    monkeypatch.setattr("app.main.store", SQLiteStore(str(tmp_path / "lnkd.db")))
    monkeypatch.setattr("app.main.sheets_tracker", GoogleSheetsTracker())
    client = TestClient(app)
    resp = client.post(
        "/api/linkedin/intake",
        json={
            "post_url": "https://lnkd.in/p/dvE39gPm",
            "post_text": "Hiring: .NET Developer in Bengaluru. C# ASP.NET Core SQL Server 2 years. Resume: hr@sampleco.com",
        },
    )
    assert resp.status_code == 200
    assert resp.json()["published_hr_email"] == "hr@sampleco.com"


def test_linkedin_intake_parses_implementation_partners_and_hiring_line(tmp_path, monkeypatch):
    monkeypatch.setattr("app.main.store", SQLiteStore(str(tmp_path / "imp.db")))
    monkeypatch.setattr("app.main.sheets_tracker", GoogleSheetsTracker())
    client = TestClient(app)
    post_text = (
        "C2C and W2 positions/ Direct clients/ Implementation Partners/All Over USA\n"
        "Hiring: .NET Developer with Angular Experience - New York City, NY (Hybrid) - Only locals\n"
        "Looking for C#, .NET Web API, Angular 16+, MS SQL Server.\n"
        "Share your updated resume: divya.chandu@atlantisitgroup.com"
    )
    resp = client.post(
        "/api/linkedin/intake",
        json={"post_url": "https://lnkd.in/p/dvE39gPm", "post_text": post_text},
    )
    assert resp.status_code == 200
    assert resp.json()["eligibility"]["decision"] == "REJECT"
    jobs = client.get("/api/jobs").json()
    assert jobs[0]["company"] == "Atlantisitgroup"
    assert jobs[0]["job_title"] == ".NET Developer with Angular Experience"
    assert jobs[0]["job_location"] == "New York City, NY"


def test_linkedin_intake_parses_ite_corp_junior_dotnet_egypt(tmp_path, monkeypatch):
    monkeypatch.setattr("app.main.store", SQLiteStore(str(tmp_path / "ite.db")))
    monkeypatch.setattr("app.main.sheets_tracker", GoogleSheetsTracker())
    client = TestClient(app)
    post_text = (
        "WE ARE HIRING Information Technology of Egypt Corporation - ITE Corp "
        "We are looking for the following positions: "
        "1- Junior .Net Developer 2- Junior Power Platform Developer "
        "If you are Interested kindly send your CV to Palbert@itecorp.net with the title in the subject line."
    )
    resp = client.post(
        "/api/linkedin/intake",
        json={"post_url": "https://lnkd.in/p/dPSuqbpD", "post_text": post_text},
    )
    assert resp.status_code == 200
    data = resp.json()
    assert data["eligibility"]["decision"] in ("ACCEPT", "REVIEW")
    assert data["published_hr_email"] == "Palbert@itecorp.net"
    jobs = client.get("/api/jobs").json()
    assert jobs[0]["job_title"] == "Junior .Net Developer"
    assert jobs[0]["job_location"] == "Egypt"


def test_linkedin_intake_html_form_renders():
    client = TestClient(app)
    resp = client.get("/linkedin-intake")
    assert resp.status_code == 200
    assert "LinkedIn Post Intake" in resp.text


def test_linkedin_intake_allows_description_only_without_url(tmp_path, monkeypatch):
    monkeypatch.setattr("app.main.store", SQLiteStore(str(tmp_path / "desc_only.db")))
    monkeypatch.setattr("app.main.sheets_tracker", GoogleSheetsTracker())
    client = TestClient(app)

    post_text = (
        "Tanu Kharb (JP IT Staffing) — HIRING NOW | Application Developer | USA (Remote / Hybrid). "
        "Skills: .NET Core, C#, SQL databases, REST APIs. Email: Tanyakharb47@gmail.com"
    )
    resp = client.post("/api/linkedin/intake", json={"post_url": "", "post_text": post_text})
    assert resp.status_code == 200
    data = resp.json()
    assert data["published_hr_email"] == "Tanyakharb47@gmail.com"
    jobs = client.get("/api/jobs").json()
    assert jobs[0]["company"] == "JP IT Staffing"
    assert jobs[0]["job_title"] == "Application Developer"
    assert jobs[0]["source_url"] == ""


def test_linkedin_intake_extracts_embedded_lnkd_url_and_location(tmp_path, monkeypatch):
    monkeypatch.setattr("app.main.store", SQLiteStore(str(tmp_path / "embedded_url.db")))
    monkeypatch.setattr("app.main.sheets_tracker", GoogleSheetsTracker())
    client = TestClient(app)

    post_text = (
        "Narendra Kumar (QuickHire) — Hiring Alert – .NET + React Developer. "
        "Experience: 1–3 Years. Location: Ahmedabad, India (On-site). "
        "Skills: .NET Core, ASP.NET, C#, React.js. Apply: https://lnkd.in/dGrDeQ9Q"
    )
    resp = client.post("/api/linkedin/intake", json={"post_text": post_text})
    assert resp.status_code == 200
    jobs = client.get("/api/jobs").json()
    assert jobs[0]["company"] == "QuickHire"
    assert jobs[0]["job_title"] == ".NET + React Developer"
    assert jobs[0]["job_location"] == "Ahmedabad, India (On-site)"
    assert jobs[0]["source_url"] == "https://lnkd.in/dGrDeQ9Q"


def test_linkedin_intake_rejects_empty_url_and_empty_description():
    client = TestClient(app)
    resp = client.post("/api/linkedin/intake", json={"post_url": "", "post_text": ""})
    assert resp.status_code == 400
