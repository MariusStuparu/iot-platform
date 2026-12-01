from src.config import Settings


def test_smtp_host_carrying_a_port_is_split():
    s = Settings(smtp_host="mail.example.com:465", smtp_port=25)
    assert s.smtp_hostname == "mail.example.com"
    assert s.smtp_resolved_port == 465


def test_smtp_host_without_a_port_falls_back():
    s = Settings(smtp_host="mail.example.com", smtp_port=587)
    assert s.smtp_hostname == "mail.example.com"
    assert s.smtp_resolved_port == 587


def test_non_numeric_tail_is_not_mistaken_for_a_port():
    s = Settings(smtp_host="mail.example.com:smtp", smtp_port=587)
    assert s.smtp_resolved_port == 587


def test_recipients_are_split_and_stripped():
    s = Settings(mail_to=" a@example.com , b@example.com ")
    assert s.mail_recipients == ["a@example.com", "b@example.com"]


def test_no_recipients_yields_empty_list():
    assert Settings(mail_to="").mail_recipients == []


def test_plug_ids_parse_and_default_empty():
    assert Settings(plug_device_ids="181, 185").plug_ids == [181, 185]
    assert Settings(plug_device_ids="").plug_ids == []


def test_schedule_defaults():
    s = Settings()
    assert (s.daily_hour, s.daily_minute) == (10, 0)
    assert (s.monthly_hour, s.monthly_minute, s.monthly_day) == (10, 30, 1)
    assert s.max_catchup_hours == 12
    assert s.report_timezone == "Europe/Bucharest"
    assert s.dry_run is False
    assert s.smtp_tls_mode == "implicit"


def test_postgres_dsn_shape():
    s = Settings(
        postgres_user="u", postgres_password="p", postgres_host="h", postgres_port=5432, postgres_db="d"
    )
    assert s.postgres_dsn == "postgresql://u:p@h:5432/d"
