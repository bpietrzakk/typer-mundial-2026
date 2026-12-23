from domain.emails import account_for_email, same_email


FIRST = {"id": 1, "email": "Ala@example.com"}
SECOND = {"id": 2, "email": "ala@example.com"}


def test_letter_case_does_not_matter():
    assert same_email("Ala@Example.com", "ala@example.COM")
    assert not same_email("ala@example.com", "ola@example.com")


def test_exact_spelling_picks_its_own_account():
    assert account_for_email([FIRST, SECOND], "ala@example.com") == SECOND


def test_single_account_is_found_by_any_spelling():
    assert account_for_email([FIRST], "ALA@example.com") == FIRST


def test_shared_address_needs_the_exact_spelling():
    assert account_for_email([FIRST, SECOND], "ALA@example.com") is None


def test_unknown_address_has_no_account():
    assert account_for_email([], "ala@example.com") is None
