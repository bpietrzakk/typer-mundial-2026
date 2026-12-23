# what counts as the same address and which account it maps to (docs/decisions.md #015).
# pure functions, accounts are {"id", "email"} dicts


def same_email(first: str, second: str) -> bool:
    # letter case is ignored, by the same lower() as the admin list and the rate limit keys
    return first.lower() == second.lower()


def account_for_email(accounts: list[dict], email: str) -> dict | None:
    # accounts that all have this address. the exact spelling wins, otherwise the
    # only account. with several and none exact there is no right one to pick: None
    for account in accounts:
        if account["email"] == email:
            return account
    return accounts[0] if len(accounts) == 1 else None
