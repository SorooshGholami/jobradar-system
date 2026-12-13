from pathlib import Path

import yaml

from jobradar.config import Profile
from jobradar.pipeline.rules import apply_rules

_PROFILE_PATH = Path(__file__).resolve().parents[1] / "config" / "profile.yaml"
if not _PROFILE_PATH.exists():
    _PROFILE_PATH = Path(__file__).resolve().parents[1] / "config" / "profile.example.yaml"
PROFILE = Profile.model_validate(yaml.safe_load(_PROFILE_PATH.read_text(encoding="utf-8")))


def rules(title, description="", lang="en", extra="", work_mode_raw=""):
    return apply_rules(title=title, description=description, posting_lang=lang, profile=PROFILE, extra_text=extra, work_mode_raw=work_mode_raw)


def test_remote_only_needs_an_explicit_statement():
    # Words about the work itself are not a work arrangement.
    for text in (
        "Remote IT support to company global users. Remote access tools such as RDP.",
        "Experience with firmware update processes for remote hardware devices.",
        "Maintain secure Terraform remote state.",
        "Flexible workstyle: enjoy remote work possibilities and flexible hours.",
        "Remote work options subject to the type of position.",
    ):
        assert rules("Service Desk Analyst", text)["work_mode"] == "unknown", text
    for text in (
        "Work model: 100% remote. Budget: 140 PLN/h.",
        "Model: remoteEmployment type: full-time",
        "We are a remote-first company.",
        "Ta praca jest w pełni zdalna.",
    ):
        assert rules("Admin", text)["work_mode"] == "remote", text


def test_structured_work_mode_from_the_board_wins():
    assert rules("Admin", "Join the team.", work_mode_raw="REMOTE")["work_mode"] == "remote"
    assert rules("Admin", "Join the team.", work_mode_raw="REMOTE, HYBRID, ONSITE")["work_mode"] == "hybrid"
    assert rules("Admin", "Join the team.", work_mode_raw="REMOTE, ONSITE")["work_mode"] == "hybrid"
    assert rules("Admin", "Work model: 100% remote.", work_mode_raw="HYBRID")["work_mode"] == "hybrid"
    assert rules("Admin", "Remote support for users.", work_mode_raw="ONSITE")["work_mode"] == "onsite"
    assert rules("Admin", "This position is fully remote.", work_mode_raw="")["work_mode"] == "remote"
    flagged = rules("IT Support Engineer", "Manage office access control systems.", work_mode_raw="remote")
    assert flagged["work_mode"] == "remote" and flagged["remote_in_text"] is False
    assert rules("Admin", "This position is fully remote.", work_mode_raw="remote")["remote_in_text"] is True


def test_title_excluded_and_off_domain():
    excluded = ["Senior Linux Administrator", "Sr. Network Engineer", "Kierownik infrastruktury", "Starszy administrator", "Head of Infrastructure"]
    kept = ["Linux Administrator", "Junior System Administrator", "NOC Specialist"]
    for title in excluded:
        assert rules(title)["title_excluded"] is True
    for title in kept:
        assert rules(title)["title_excluded"] is False
    # A mid level offered next to senior keeps the job (2026-10-12); lead / manager roles stay out.
    for title in ["DevOps Engineer (Mid/Senior)", "Production Engineer (senior/mid)", "DevSecOps Specialist (regular/senior)"]:
        assert rules(title)["title_excluded"] is False, title
    for title in ["Project Manager (Junior / Mid / Senior)", "Senior/Lead Automation Engineer", "Network Architect/Senior Engineer"]:
        assert rules(title)["title_excluded"] is True, title
    off = [
        "QA Engineer", "Software Engineer", "Programista Python", "Test Automation Engineer", "Sales Manager",
        "Customer Service Agent - Call Center - Night Shift", "Contact Centre Representative I",
        "Customer Care Representative", "Specjalista ds. obsługi klienta",
        "System Test Engineer (Intern)", "Tester/ka Oprogramowania",
    ]
    on = ["Linux Administrator", "NOC Engineer", "IT Support Specialist", "Customer Support Engineer"]
    for title in off:
        assert rules(title)["off_domain"] is True
    for title in on:
        assert rules(title)["off_domain"] is False
    # Web / full-stack is the one developer track he wants (2026-10-12); other developers stay out.
    for title in ["Junior Full Stack Developer", "Front-end Developer", "Junior Node.js Developer", "Programista PHP"]:
        assert rules(title)["off_domain"] is False, title
    for title in ["Java Developer", ".NET Developer", "Salesforce Developer", "Data Scientist"]:
        assert rules(title)["off_domain"] is True, title


def test_stage_families():
    cases = {
        "DevOps Engineer": ("D", "devops"),
        "Cloud Engineer": ("D", "devops"),
        "Linux Administrator": ("A", "linux_admin"),
        "Systems Administrator": ("A", "linux_admin"),
        "Administrator systemów": ("A", "linux_admin"),
        "NOC Engineer": ("A", "noc"),
        "Specjalista NOC": ("A", "noc"),
        "Infrastructure Engineer": ("A", "infrastructure"),
        "Monitoring Engineer": ("A", "infrastructure"),
        "Python Automation Engineer": ("A", "automation"),
        "Automation Engineer": ("A", "automation"),
        "Production Support Engineer": ("A", "production_support"),
        "Technical Support Engineer": ("A", "technical_support"),
        "Network Administrator": ("B", "network_admin"),
        "Administrator sieci": ("B", "network_admin"),
        "SOC Analyst": ("B", "soc"),
        "Data Center Technician": ("B", "datacenter"),
        "IT Support Specialist": ("C", "it_support"),
        "Service Desk Analyst": ("C", "it_support"),
        "Accountant": ("none", "none"),
        # Missed until 2026-10-12: stage none (-30), so the LLM never saw them.
        "IT Administrator": ("A", "linux_admin"),
        "Junior Administrator IT (k/m/n)": ("A", "linux_admin"),
        "Windows Administrator": ("A", "linux_admin"),
        "IT Infrastructure Administrator (Windows & Azure)": ("A", "linux_admin"),
        "Operations Engineer (Linux)": ("A", "infrastructure"),
        "VMware, Linux/Windows Administrator": ("A", "linux_admin"),
        "PaaS Administrator (L3) – OpenShift (Red Hat)": ("A", "infrastructure"),
        "Operations Engineer - 2nd Line Technical Support": ("A", "infrastructure"),
        "2nd line Support Specialist, Deposits Application": ("A", "production_support"),
        "Technical Support Associate with English": ("A", "technical_support"),
        "Tech Support L2 Professional": ("A", "technical_support"),
        "Network Technician": ("B", "network_admin"),
        "Cyber Defense GSOC L2 Analyst": ("B", "soc"),
        "Specialist, Service Owner Datacenter & Server Room": ("B", "datacenter"),
        "ServiceDesk Engineer": ("C", "it_support"),
        "1st Line Analyst with English": ("C", "it_support"),
        "IT On-Site Support Specialist": ("C", "it_support"),
        "Onsite IT Specialist": ("C", "it_support"),
        "Payments Support Specialist EMEA": ("none", "none"),
        # IoT / embedded, searched since 2026-10-12.
        "IoT Engineer": ("C", "iot"),
        "Embedded Linux Engineer": ("C", "iot"),
        "Embedded Systems Technician": ("C", "iot"),
        # Web / full-stack, searched since 2026-10-12.
        "Junior Full Stack Developer": ("D", "web"),
        "Frontend Developer (React)": ("D", "web"),
        "Node.js Developer": ("D", "web"),
        "Junior PHP Developer": ("D", "web"),
        "Web Developer": ("D", "web"),
    }
    for title, expected in cases.items():
        found = rules(title)
        assert (found["stage"], found["role_family"]) == expected, title
    assert rules("Test Automation Engineer")["role_family"] != "automation"


def test_polish_years_contract_mode_degree_foreigners():
    assert rules("Admin", "Wymagana znajomość języka polskiego.")["polish"] == "required"
    assert rules("Admin", "The team needs fluent Polish for this office role.")["polish"] == "required"
    assert rules("Admin", "Polish B2 is expected from day one.")["polish"] == "required"
    assert rules("Admin", "Polish language is a plus for this team.")["polish"] == "nice_to_have"
    assert rules("Admin", "Język polski mile widziany w zespole.")["polish"] == "nice_to_have"
    assert rules("Admin", "Polish is not required for this position.")["polish"] == "not_required"
    assert rules("Admin", "English only environment for the whole team.")["polish"] == "not_required"
    assert rules("Admin", "Administracja serwerami jest w firmie oraz na zmiany.", lang="pl")["polish"] == "implied_by_language"
    assert rules("Admin", "We run linux and bash for the platform.")["polish"] == "unknown"

    assert rules("Admin", "At least 3 years of experience with linux.")["years_required"] == 3
    assert rules("Admin", "Minimum 2 years experience in operations.")["years_required"] == 2
    assert rules("Admin", "5+ years of experience required.")["years_required"] == 5
    assert rules("Admin", "Wymagane 3 lata doświadczenia w administracji.")["years_required"] == 3
    assert rules("Admin", "Min. 2 lata doświadczenia przy sieciach.")["years_required"] == 2
    assert rules("Admin", "A friendly team with ten people in the office.")["years_required"] is None
    assert rules("Admin", "No prior experience is needed for this role.")["years_required"] is None

    assert rules("Admin", "Umowa o pracę na pełen etat.")["contract"] == "uop"
    assert rules("Admin", "Employment contract with benefits.")["contract"] == "uop"
    assert rules("Admin", "Contract type is B2B only.")["contract"] == "b2b"
    assert rules("Admin", "Umowa o pracę or B2B.")["contract"] == "mixed"
    assert rules("Admin", "Umowa zlecenie na czas określony.")["contract"] == "civil"
    assert rules("Admin", "A permanent role in the team.")["contract"] == "unknown"

    assert rules("Admin", "This position is fully remote.")["work_mode"] == "remote"
    assert rules("Admin", "Praca zdalna z dowolnego miejsca.")["work_mode"] == "remote"
    assert rules("Admin", "Remote or hybrid from Kraków.")["work_mode"] == "hybrid"
    assert rules("Admin", "Hybrid role, three days in the office.")["work_mode"] == "hybrid"
    assert rules("Admin", "Praca stacjonarna w biurze w Krakowie.")["work_mode"] == "onsite"
    assert rules("Admin", "Onsite role at the Warsaw office.")["work_mode"] == "onsite"
    assert rules("Admin", "Join our infrastructure team.")["work_mode"] == "unknown"

    assert rules("Admin", "A bachelor degree in computer science is required.")["degree_required"] == "required"
    assert rules("Admin", "Wykształcenie wyższe jest wymagane.")["degree_required"] == "required"
    assert rules("Admin", "A university degree is a plus.")["degree_required"] == "preferred"
    assert rules("Admin", "No degree required for this role.")["degree_required"] == "no"
    assert rules("Admin", "We care about how you work.")["degree_required"] == "unknown"

    assert rules("Admin", "Employer will sponsor a work permit.")["foreigners_signal"] is True
    assert rules("Admin", "Relocation package and visa support.")["foreigners_signal"] is True
    assert rules("Admin", "Praca dla obcokrajowców w zespole międzynarodowym.")["foreigners_signal"] is True
    assert rules("Admin", "Local team, Polish citizens only, no mention of permits.")["foreigners_signal"] is False
    assert rules("Admin", "Standard office benefits and a laptop.")["foreigners_signal"] is False

    assert rules("Junior Linux Administrator", "No experience needed.")["junior_signal"] is True
    assert rules("Admin", "Stanowisko dla stażysta bez doświadczenia.")["junior_signal"] is True
    assert rules("Admin", "Entry level role, trainee programme.")["junior_signal"] is True
    assert rules("Linux Administrator", "Established team.")["junior_signal"] is False
    assert rules("Admin", "Five people in the rotation.")["junior_signal"] is False


def test_skill_match_weights_and_empty():
    # matched weight 6, one gap: round(100 * (6 + 6) / (6 + 2 + 12)) = 60
    found = rules("Linux Administrator", "We run linux, bash and kubernetes in production.")
    assert found["skill_match_rules"] == 60
    assert "kubernetes" in found["missing_skills"]
    empty = rules("Linux Administrator", "A friendly team that likes coffee and long walks.")
    assert empty["skill_match_rules"] == 50
    assert empty["matched_skills"] == []


def test_skill_match_does_not_saturate_on_few_keywords():
    one = rules("Admin", "Experience with linux is useful.")["skill_match_rules"]
    assert one == 60  # (3 + 6) / (3 + 12)
    many_text = "We use linux, nginx, systemd, ssh, python, snmp, mikrotik and vlan daily."
    many = rules("Admin", many_text)["skill_match_rules"]
    assert many == 83  # (24 + 6) / (24 + 12)
    assert 50 < one < many < 100
    with_gaps = rules("Admin", many_text + " Also ansible, kubernetes and terraform.")["skill_match_rules"]
    assert with_gaps < many
    gaps_only = rules("Admin", "Ansible, kubernetes and terraform every day.")["skill_match_rules"]
    assert gaps_only == 33  # (0 + 6) / (0 + 6 + 12)



def test_third_language_in_title():
    assert rules("Junior Infrastructure Engineer (with German)")["other_languages_title"] == ["german"]
    assert sorted(rules("IT Support Specialist with Dutch and French")["other_languages_title"]) == ["dutch", "french"]
    assert rules("German-speaking Service Desk Analyst")["other_languages_title"] == ["german"]
    assert rules("Specjalista IT z językiem niemieckim")["other_languages_title"] == ["german"]
    assert rules("Linux Administrator")["other_languages_title"] == []
    assert rules("IT Support with English")["other_languages_title"] == []
    # Only the title counts: a body mention is often "nice to have".
    assert rules("Linux Administrator", "German is a plus.")["other_languages_title"] == []


def test_polish_senior_forms_are_excluded():
    for title in [
        "Starsza/y Specjalistka/a ds. Infrastruktury Informatycznej - NOC",
        "Starsza Administratorka Systemów",
        "Główna Specjalistka ds. Sieci",
        "Główny Specjalista ds. Infrastruktury",
    ]:
        assert rules(title)["title_excluded"] is True, title
    assert rules("Specjalistka ds. Infrastruktury IT")["title_excluded"] is False


def test_visa_as_a_company_name_is_not_a_foreigner_signal():
    assert rules("Systems Administrator", "Visa is a world leader in digital payments.")["foreigners_signal"] is False
    assert rules("Admin", "Join VISA Poland in Warsaw.")["foreigners_signal"] is False
    for text in [
        "We offer visa support for international hires.",
        "Visa sponsorship is available.",
        "We help with the visa process and relocation.",
        "Assistance with your visa and work permit.",
        "Pomagamy w uzyskaniu wizy.",
    ]:
        assert rules("Admin", text)["foreigners_signal"] is True, text


def test_shift_work_and_night_shifts():
    from jobradar.pipeline.rules import AGENCY_PATTERN

    assert rules("Support", "24/7 rotational shifts including weekends.")["shift"] == "shift"
    assert rules("Support", "Praca zmianowa w systemie 3-zmianowym.")["shift"] == "shift"
    assert rules("Support", "Customer Service Agent - Night Shift")["shift"] == "night"
    assert rules("Support", "Gotowość do pracy w nocy.")["shift"] == "night"
    for text in ("We run a 24/7 service.", "Shift left security in CI.", "On-call rotation once a month.", "5 days on, 2 days off"):
        assert rules("Admin", text)["shift"] == "none", text
    for name in ("Belvedere Recruitment", "AVENGA (Agencja Pracy, nr KRAZ: 8448)", "Antal", "Michael Page", "Tap.Talent"):
        assert AGENCY_PATTERN.search(name.casefold()), name
    for name in ("Air Space Intelligence", "F5 Networks", "Akamai Technologies"):
        assert not AGENCY_PATTERN.search(name.casefold()), name


def test_a_company_age_is_not_a_years_requirement():
    text = "We have 32+ years of experience as a global partner. Requirements: 2 years of experience with Zabbix."
    assert rules("Observability Engineer", text)["years_required"] == 2
    assert rules("Observability Engineer", "Over 30 years of experience in distribution.")["years_required"] is None


def test_refused_sponsorship_is_negative_not_a_foreigner_signal():
    refusals = [
        "Visa sponsorship is not available for this position.",
        "Relocation support is not provided.",
        "Please note that we will not sponsor applicants for work visas.",
        "Sponsorship? No.",
        "Candidates must possess a legal work permit in Poland.",
        "Candidates must have the pre-existing legal right to work in Poland.",
        "Right to work in Poland without a work permit.",
        "You must be eligible to work in Poland.",
        "EU citizens only.",
        "W chwili obecnej nie jesteśmy w stanie zapewnić sponsoringu wiz pracowniczych.",
        "Wymagane posiadanie prawa do pracy w Polsce.",
    ]
    for text in refusals:
        found = rules("Linux Administrator", text)
        assert found["no_sponsorship"] is True, text
        assert found["foreigners_signal"] is False, text
    offers = [
        "We offer a relocation package and visa sponsorship.",
        "We help with the work permit process for candidates from outside the EU.",
        "Pomagamy w uzyskaniu zezwolenia na pracę.",
        "Relocation support to Gdańsk.",
    ]
    for text in offers:
        found = rules("Linux Administrator", text)
        assert found["no_sponsorship"] is False, text
        assert found["foreigners_signal"] is True, text


def test_new_resume_skills_and_title_families():
    """Resume of 2026-12-11: Docker / Compose / CI/CD / GitHub Actions are gaps; Nginx reverse proxy, PM2, rsync, Raspberry Pi are skills."""
    found = rules("Admin", "Docker and Docker Compose, CI/CD with GitHub Actions, Nginx reverse proxy, PM2, rsync and Raspberry Pi sensors.")
    assert {"nginx reverse proxy", "pm2", "rsync", "raspberry pi"} <= set(found["matched_skills"])
    assert {"docker", "docker compose", "ci/cd", "github actions"} <= set(found["missing_skills"])
    for title in ("Network Security Engineer", "Cyber Security Analyst", "IT Security Specialist", "Specjalista ds. bezpieczeństwa IT"):
        assert rules(title)["stage"] == "B" and rules(title)["role_family"] == "security", title
    assert rules("SOC Analyst")["role_family"] == "soc"
    for title in ("Systems Engineer", "Linux System Engineer", "Inżynier systemów"):
        assert rules(title)["stage"] == "A", title
