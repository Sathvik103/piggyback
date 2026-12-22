"""Neon's pooler drops LISTEN, so the app connects to the direct endpoint instead."""

from db.repo import direct_url


def test_neon_pooler_host_becomes_the_direct_endpoint():
    pooled = "postgresql://u:p%40ss@ep-spring-hat-123-pooler.c-10.us-east-2.aws.neon.tech/neondb?sslmode=require&channel_binding=require"
    assert direct_url(pooled) == (
        "postgresql://u:p%40ss@ep-spring-hat-123.c-10.us-east-2.aws.neon.tech/neondb?sslmode=require&channel_binding=require"
    )


def test_other_urls_are_unchanged():
    for url in (
        "postgresql://u:p@ep-spring-hat-123.c-10.us-east-2.aws.neon.tech/neondb?sslmode=require",  # already direct
        "postgresql://piggyback:piggyback@localhost:5433/piggyback",
        "postgresql://u:p@db-pooler.example.com/x",  # a "-pooler" host that isn't Neon
        "postgresql://u:ep-x-pooler@host.neon.tech/x",  # "-pooler" only in the password
    ):
        assert direct_url(url) == url
