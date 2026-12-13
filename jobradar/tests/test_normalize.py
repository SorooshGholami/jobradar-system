from jobradar.pipeline.normalize import (
    dedupe_key,
    detect_language,
    norm_key_part,
    normalize_city,
)

ALIASES = {
    "Krakow": "Kraków",
    "Cracow": "Kraków",
    "Warsaw": "Warszawa",
    "Wroclaw": "Wrocław",
    "Lodz": "Łódź",
}


def test_city_suffix_and_alias():
    assert normalize_city("Cracow Metropolitan Area", ALIASES) == "Kraków"
    assert normalize_city("  WARSAW   metropolitan area ", ALIASES) == "Warszawa"
    assert normalize_city("Greater Poland", ALIASES) == "Greater Poland"
    assert normalize_city("Kraków", ALIASES) == "Kraków"
    assert normalize_city("Lodz", ALIASES) == "Łódź"
    assert normalize_city("Warszawa (Mazowieckie)", ALIASES) == "Warszawa"
    assert normalize_city("Warsaw (Masovia)", ALIASES) == "Warszawa"
    assert normalize_city("(remote)", ALIASES) == "(remote)"


def test_diacritics_gender_and_legal_suffixes():
    assert norm_key_part("Łódź") == "lodz"
    assert norm_key_part("Żabka") == "zabka"
    assert "k/m" not in norm_key_part("Specjalista (k/m)")
    assert norm_key_part("Acme Sp. z o.o.") == "acme"
    assert norm_key_part("Acme S.A. Poland") == "acme"
    left = dedupe_key("Acme Sp. z o.o.", "Linux Administrator (k/m)", "Kraków")
    right = dedupe_key("acme", "linux administrator", "Krakow")
    assert left == right


def test_dot_com_suffix_is_removed():
    assert norm_key_part("Amazon.com") == "amazon"
    assert norm_key_part("monday.com") == "monday"
    assert norm_key_part("Comcast") == "comcast"
    assert norm_key_part("Dot.Company") == "dot company"
    assert dedupe_key("Amazon.com", "IT support Associate", "Dobromierz") == dedupe_key(
        "Amazon", "IT support Associate", "Dobromierz"
    )


def test_language_detection_six_samples():
    polish = [
        "Szukamy osoby która jest odpowiedzialna oraz zajmuje się siecią i nie tylko do pracy w zespole na miejscu dla klienta.",
        "Administrator jest potrzebny do pracy w firmie oraz na zmiany i nie wymaga relokacji dla zespołu.",
        "Oferta jest na stanowisko w dziale oraz do zespołu i nie obejmuje pracy dla innego miasta.",
    ]
    english = [
        "We are looking for an engineer to join our team and work with the infrastructure of the company in Poland for our clients.",
        "The role is with our operations team and you will work for the company to keep the platform of the service in good shape.",
        "You will work with the team and for our customers to improve the monitoring of the systems in the office.",
    ]
    assert [detect_language(text) for text in polish] == ["pl", "pl", "pl"]
    assert [detect_language(text) for text in english] == ["en", "en", "en"]


def test_same_company_and_title_in_another_city_is_one_job():
    # justjoin.it publishes one offer per city; the candidate applies once.
    assert dedupe_key("Gcore", "SOC Analyst", "Kraków") == dedupe_key("Gcore", "SOC Analyst", "Warszawa")
    assert dedupe_key("Gcore", "SOC Analyst", "Kraków") != dedupe_key("Gcore", "NOC Engineer", "Kraków")
    # Without a company name the city still separates two posts.
    assert dedupe_key(None, "IT Support", "Kraków") != dedupe_key(None, "IT Support", "Warszawa")
    assert dedupe_key("", "IT Support", "Kraków") != dedupe_key("", "IT Support", "Warszawa")
