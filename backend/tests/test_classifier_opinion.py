"""Opinion section is Nadeem-only (owner recovery order 2026-12-20)."""
from backend.app.services.classifier import classify_section


def test_nadeem_piece_is_opinion():
    assert classify_section({
        "author": "Nadeem",
        "title": "A view is not worth a life on the pavement",
        "category": "world",
    }) == "opinion"


def test_sports_column_tagged_opinion_files_under_sports():
    assert classify_section({
        "title": "Joshua respects Fury but they will never be friends",
        "category": "opinion",
        "body_text": "The boxer spoke about boxing, the championship "
                     "and his rival after the fight.",
    }) == "sports"


def test_wire_commentary_without_subject_files_world_not_opinion():
    assert classify_section({
        "title": "A review of broadcast coverage",
        "category": "opinion",
        "body_text": "This editorial column is commentary and opinion.",
    }) == "world"


def test_opinion_override_ignored_for_non_nadeem():
    assert classify_section({
        "title": "Council approves new budget",
        "section_override": "opinion",
        "body_text": "The council voted on the budget.",
    }) != "opinion"
