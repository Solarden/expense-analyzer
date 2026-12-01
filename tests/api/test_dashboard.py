"""HTTP tests for the minimal dashboard.

Dashboard routes require login, so these use the ``auth_client`` fixture (a
TestClient already logged in as a freshly-created user). ``db_session`` creates
the schema on the same (temp) engine the app uses. Model builders and the shared
``fake_importer`` registry fixture come from conftest.
"""

from collections.abc import Callable

import pytest
from fastapi import status
from fastapi.testclient import TestClient
from sqlmodel import Session, select

from expense_analyzer.importers import registry as importer_registry
from expense_analyzer.models import Account, Category, CategoryKind, Transaction
from expense_analyzer.queries.core import users


def test_index_renders(auth_client: TestClient, db_session: Session):
    resp = auth_client.get("/dashboard")
    assert resp.status_code == status.HTTP_200_OK
    assert "Expense Analyzer" in resp.text


def test_dashboard_home_is_overview(auth_client: TestClient, db_session: Session):
    body = auth_client.get("/dashboard").text
    assert "Overview" in body
    assert "Add account" not in body


def test_settings_page_is_config(auth_client: TestClient, db_session: Session):
    body = auth_client.get("/dashboard/settings").text
    assert "Add account" in body
    assert "Add category" in body


def test_create_account_then_listed(auth_client: TestClient, db_session: Session):
    resp = auth_client.post(
        "/dashboard/accounts",
        data={"name": "PKO checking", "type": "bank"},
        follow_redirects=False,
    )
    assert resp.status_code == status.HTTP_303_SEE_OTHER
    assert auth_client.get("/dashboard/settings").text.count("PKO checking") >= 1


# --- Account number / IBAN (friendly name stays; number is reference data) ---

# A well-known valid Polish IBAN test value (passes the mod-97 checksum).
VALID_IBAN = "PL61109010140000071219812874"


@pytest.mark.parametrize(
    "typed, stored",
    [
        ("pl61 1090 1014 0000 0712 1981 2874", VALID_IBAN),  # IBAN -> canonical
        ("  ", None),  # blank -> no number
        ("  xtb-Acc-123  ", "xtb-Acc-123"),  # non-IBAN kept as typed (only trimmed)
    ],
)
def test_create_account_number_normalization(
    auth_client: TestClient, db_session: Session, typed: str, stored: str | None
):
    auth_client.post("/dashboard/accounts", data={"name": "Acc", "type": "bank", "number": typed})

    assert db_session.exec(select(Account)).one().number == stored


def test_create_account_number_shown_on_settings(auth_client: TestClient, db_session: Session):
    # A stored IBAN is displayed (canonicalised) on the settings page.
    typed = "pl61 1090 1014 0000 0712 1981 2874"
    auth_client.post("/dashboard/accounts", data={"name": "PKO", "type": "bank", "number": typed})

    assert VALID_IBAN in auth_client.get("/dashboard/settings").text


@pytest.mark.parametrize(
    "data",
    [
        {"name": "Acc", "type": "bank", "number": "PL00109010140000071219812874"},  # bad checksum
        {"name": "   ", "type": "bank"},  # blank name (was silently accepted before)
        {"name": "", "type": "bank"},  # empty name, which FastAPI drops as missing
    ],
)
def test_create_account_rejected_writes_nothing(
    auth_client: TestClient, db_session: Session, data: dict
):
    resp = auth_client.post("/dashboard/accounts", data=data)
    assert resp.status_code == status.HTTP_400_BAD_REQUEST
    assert db_session.exec(select(Account)).all() == []  # nothing written


@pytest.mark.parametrize(
    ("submitted_owner", "expected_error"),
    [
        # Jinja escapes the apostrophe in "doesn't", so match on a plain fragment.
        ("abc", "exist"),  # unparseable must be refused, not read as "shared"
        ("9999", "exist"),
        ("inactive", "deactivated"),
    ],
)
def test_account_owner_must_be_a_real_active_member(
    auth_client: TestClient, db_session: Session, submitted_owner: str, expected_error: str
):
    """A bad owner id is refused, never coerced to "shared"."""
    gone = users.create_user(db_session, username="gone", name="Gone", password="pw123456")
    gone.is_active = False
    db_session.add(gone)
    db_session.commit()
    owner_id = str(gone.id) if submitted_owner == "inactive" else submitted_owner

    resp = auth_client.post(
        "/dashboard/accounts",
        data={"name": "Acc", "type": "bank", "number": "", "owner_id": owner_id},
    )

    assert resp.status_code == status.HTTP_400_BAD_REQUEST
    assert expected_error in resp.text
    assert db_session.exec(select(Account)).all() == []


def test_edit_account_assigns_and_clears_the_owner(
    auth_client: TestClient, db_session: Session, make_account: Callable[..., Account]
):
    """A blank owner on the edit form means "shared" — full-form semantics."""
    member = users.create_user(db_session, username="bob", name="Bob", password="pw123456")
    acc = make_account(name="mBank")
    base = {"name": "mBank", "type": "bank", "number": ""}

    auth_client.post(f"/dashboard/accounts/{acc.id}/edit", data=base | {"owner_id": str(member.id)})
    db_session.refresh(acc)
    assert acc.owner_id == member.id

    auth_client.post(f"/dashboard/accounts/{acc.id}/edit", data=base | {"owner_id": ""})
    db_session.refresh(acc)

    assert acc.owner_id is None


def test_edit_account_renames_and_sets_number(
    auth_client: TestClient, db_session: Session, make_account: Callable[..., Account]
):
    acc = make_account(name="61 1090 1014")  # named by number before the rename
    auth_client.post(
        f"/dashboard/accounts/{acc.id}/edit",
        data={"name": "  PKO checking  ", "type": "bank", "number": VALID_IBAN},
        follow_redirects=False,
    )
    db_session.refresh(acc)
    assert acc.name == "PKO checking"  # whitespace trimmed
    assert acc.number == VALID_IBAN


def test_edit_account_unknown_404(auth_client: TestClient, db_session: Session):
    resp = auth_client.post(
        "/dashboard/accounts/9999/edit",
        data={"name": "PKO checking", "type": "bank"},
        follow_redirects=False,
    )

    assert resp.status_code == status.HTTP_404_NOT_FOUND


@pytest.mark.parametrize("name", ["   ", ""])
def test_edit_account_empty_name_rejected(
    auth_client: TestClient,
    db_session: Session,
    make_account: Callable[..., Account],
    name: str,
):
    acc = make_account(name="PKO checking")
    resp = auth_client.post(
        f"/dashboard/accounts/{acc.id}/edit",
        data={"name": name, "type": "bank"},
    )
    assert resp.status_code == status.HTTP_400_BAD_REQUEST
    db_session.refresh(acc)

    assert acc.name == "PKO checking"  # unchanged


def test_create_account_error_preserves_input(auth_client: TestClient, db_session: Session):
    # A bad IBAN is rejected; the name/number the user typed survive the re-render.
    resp = auth_client.post(
        "/dashboard/accounts",
        data={"name": "My Bank", "type": "bank", "number": "PL00109010140000071219812874"},
    )
    assert resp.status_code == status.HTTP_400_BAD_REQUEST
    assert 'value="My Bank"' in resp.text
    assert 'value="PL00109010140000071219812874"' in resp.text
    assert db_session.exec(select(Account)).all() == []  # nothing written


def test_edit_account_error_preserves_input(
    auth_client: TestClient, db_session: Session, make_account: Callable[..., Account]
):
    # A bad IBAN on the inline edit form re-renders that row with the attempted edit.
    acc = make_account(name="Orig")
    resp = auth_client.post(
        f"/dashboard/accounts/{acc.id}/edit",
        data={"name": "Edited", "type": "bank", "number": "PL00109010140000071219812874"},
    )
    assert resp.status_code == status.HTTP_400_BAD_REQUEST
    assert 'value="Edited"' in resp.text  # the attempted name is kept, not reset to "Orig"
    assert 'value="PL00109010140000071219812874"' in resp.text
    db_session.refresh(acc)

    assert acc.name == "Orig"  # DB unchanged


def test_create_category(auth_client: TestClient, db_session: Session):
    auth_client.post("/dashboard/categories", data={"name": "Food", "kind": "expense"})
    cats = db_session.exec(select(Category)).all()
    assert [c.name for c in cats] == ["Food"]
    assert cats[0].kind == CategoryKind.expense


# --- Per-category colour ---


def test_create_category_with_colour(auth_client: TestClient, db_session: Session):
    auth_client.post(
        "/dashboard/categories",
        data={"name": "Food", "kind": "expense", "color": "#FF8800"},
    )
    cat = db_session.exec(select(Category)).one()

    assert cat.color == "#ff8800"  # normalised to lower-case


def test_create_category_blank_colour_is_none(auth_client: TestClient, db_session: Session):
    auth_client.post("/dashboard/categories", data={"name": "Food", "kind": "expense", "color": ""})

    assert db_session.exec(select(Category)).one().color is None


def test_create_category_invalid_colour_rejected(auth_client: TestClient, db_session: Session):
    resp = auth_client.post(
        "/dashboard/categories",
        data={"name": "Food", "kind": "expense", "color": "red"},
    )
    assert resp.status_code == status.HTTP_400_BAD_REQUEST
    assert db_session.exec(select(Category)).all() == []  # nothing created on bad input


# --- Full category edit (rename / change kind / set-clear colour) ---


def test_edit_category_sets_colour(
    auth_client: TestClient, db_session: Session, make_category: Callable[..., Category]
):
    cat = make_category(name="Food", kind=CategoryKind.expense)
    resp = auth_client.post(
        f"/dashboard/categories/{cat.id}/edit",
        data={"name": "Food", "kind": "expense", "color": "#3fb950"},
        follow_redirects=False,
    )
    assert resp.status_code == status.HTTP_303_SEE_OTHER
    db_session.refresh(cat)

    assert cat.color == "#3fb950"


def test_edit_category_clears_colour(
    auth_client: TestClient, db_session: Session, make_category: Callable[..., Category]
):
    cat = make_category(name="Food", kind=CategoryKind.expense, color="#3fb950")
    # The clear button wins even when a colour value is also submitted.
    auth_client.post(
        f"/dashboard/categories/{cat.id}/edit",
        data={"name": "Food", "kind": "expense", "color": "#3fb950", "clear": "1"},
        follow_redirects=False,
    )
    db_session.refresh(cat)

    assert cat.color is None


def test_edit_category_invalid_colour_rejected(
    auth_client: TestClient, db_session: Session, make_category: Callable[..., Category]
):
    cat = make_category(name="Food", kind=CategoryKind.expense)
    resp = auth_client.post(
        f"/dashboard/categories/{cat.id}/edit",
        data={"name": "Food", "kind": "expense", "color": "nope"},
    )
    assert resp.status_code == status.HTTP_400_BAD_REQUEST
    db_session.refresh(cat)

    assert cat.color is None


def test_edit_category_unknown_404(auth_client: TestClient, db_session: Session):
    resp = auth_client.post(
        "/dashboard/categories/9999/edit",
        data={"name": "Food", "kind": "expense", "color": "#3fb950"},
        follow_redirects=False,
    )

    assert resp.status_code == status.HTTP_404_NOT_FOUND


def test_edit_category_renames(
    auth_client: TestClient, db_session: Session, make_category: Callable[..., Category]
):
    cat = make_category(name="Food", kind=CategoryKind.expense)
    auth_client.post(
        f"/dashboard/categories/{cat.id}/edit",
        data={"name": "  Groceries  ", "kind": "expense"},  # whitespace is trimmed
        follow_redirects=False,
    )
    db_session.refresh(cat)

    assert cat.name == "Groceries"


def test_edit_category_changes_kind(
    auth_client: TestClient, db_session: Session, make_category: Callable[..., Category]
):
    cat = make_category(name="Salary", kind=CategoryKind.expense)
    auth_client.post(
        f"/dashboard/categories/{cat.id}/edit",
        data={"name": "Salary", "kind": "income"},
        follow_redirects=False,
    )
    db_session.refresh(cat)

    assert cat.kind == CategoryKind.income


def test_edit_category_empty_name_rejected(
    auth_client: TestClient, db_session: Session, make_category: Callable[..., Category]
):
    cat = make_category(name="Food", kind=CategoryKind.expense)
    resp = auth_client.post(
        f"/dashboard/categories/{cat.id}/edit",
        data={"name": "   ", "kind": "expense"},
    )
    assert resp.status_code == status.HTTP_400_BAD_REQUEST
    db_session.refresh(cat)

    assert cat.name == "Food"  # unchanged


def test_edit_category_empty_name_wins_over_bad_colour(
    auth_client: TestClient, db_session: Session, make_category: Callable[..., Category]
):
    # Name is the required field, so its error takes precedence (checked first).
    cat = make_category(name="Food", kind=CategoryKind.expense)
    resp = auth_client.post(
        f"/dashboard/categories/{cat.id}/edit",
        data={"name": "", "kind": "expense", "color": "nope"},
    )
    assert resp.status_code == status.HTTP_400_BAD_REQUEST

    # Autoescape turns the apostrophe into "&#39;", so match the unambiguous tail.
    assert "name can" in resp.text and "be empty" in resp.text


def test_swatch_renders_for_coloured_category(
    auth_client: TestClient, db_session: Session, make_category: Callable[..., Category]
):
    make_category(name="Food", kind=CategoryKind.expense, color="#abcdef")

    # The index Categories table renders the swatch for every coloured category.
    assert "background:#abcdef" in auth_client.get("/dashboard/settings").text


def test_no_swatch_for_colourless_category(
    auth_client: TestClient, db_session: Session, make_category: Callable[..., Category]
):
    make_category(name="Food", kind=CategoryKind.expense)

    # Colourless categories render no swatch span (the picker still defaults to one).
    assert 'class="swatch"' not in auth_client.get("/dashboard/settings").text


def test_upload_imports_transactions(
    auth_client: TestClient,
    db_session: Session,
    account: Account,
    fake_importer: str,
):
    resp = auth_client.post(
        "/dashboard/upload",
        data={"account_id": str(account.id), "importer": fake_importer},
        files={"file": ("may.csv", b"ignored-by-fake", "text/csv")},
    )
    assert resp.status_code == status.HTTP_200_OK
    assert "Imported" in resp.text

    rows = db_session.exec(select(Transaction)).all()
    assert len(rows) == 2
    assert {r.amount for r in rows} == {-12345, 1000000}


def test_categorize_sets_category_and_scope(
    auth_client: TestClient,
    db_session: Session,
    account: Account,
    make_category: Callable[..., Category],
    fake_importer: str,
):
    cat = make_category(name="Food", kind=CategoryKind.expense)

    auth_client.post(
        "/dashboard/upload",
        data={"account_id": str(account.id), "importer": fake_importer},
        files={"file": ("may.csv", b"x", "text/csv")},
    )
    tx = db_session.exec(select(Transaction)).first()

    resp = auth_client.post(
        f"/dashboard/transactions/{tx.id}/categorize",
        data={"category_id": str(cat.id), "scope": "household", "account_id": str(account.id)},
        follow_redirects=False,
    )
    assert resp.status_code == status.HTTP_303_SEE_OTHER

    db_session.refresh(tx)
    assert tx.category_id == cat.id
    assert tx.scope.value == "household"
    assert tx.source.value == "manual"


def test_rollback_hides_transactions_from_list(
    auth_client: TestClient,
    db_session: Session,
    account: Account,
    fake_importer: str,
):
    up = auth_client.post(
        "/dashboard/upload",
        data={"account_id": str(account.id), "importer": fake_importer},
        files={"file": ("may.csv", b"x", "text/csv")},
    )
    assert "Biedronka" in auth_client.get("/dashboard/transactions").text

    batch_id = db_session.exec(select(Transaction)).first().import_batch_id
    auth_client.post(f"/dashboard/batches/{batch_id}/rollback", follow_redirects=False)

    # Soft-deleted rows drop out of the transaction list.
    assert "Biedronka" not in auth_client.get("/dashboard/transactions").text
    assert up.status_code == status.HTTP_200_OK


def test_filter_params_tolerate_empty_and_garbage(auth_client: TestClient) -> None:
    """The filter bar auto-submits every '— all … —' option as an empty string, so
    empty/invalid query params must be ignored, never 422.

    Regression: changing the scope filter sent ``account_id=`` (the "all accounts"
    option) and FastAPI 422'd trying to parse "" as int. Empty + garbage values for
    every typed filter now resolve to "no filter".
    """
    # The exact reported case: scope picked, account left on "all accounts".
    reported = auth_client.get(
        "/dashboard/transactions",
        params={"account_id": "", "scope": "private", "month": "", "category": ""},
    )
    assert reported.status_code == status.HTTP_200_OK

    # Siblings: empty scope ("any"), empty page, and hand-edited garbage are ignored.
    garbage = auth_client.get(
        "/dashboard/transactions",
        params={"account_id": "abc", "scope": "nonsense", "page": ""},
    )

    assert garbage.status_code == status.HTTP_200_OK


def test_upload_unknown_account_shows_error(
    auth_client: TestClient,
    db_session: Session,
    fake_importer: str,
):
    resp = auth_client.post(
        "/dashboard/upload",
        data={"account_id": "999", "importer": fake_importer},
        files={"file": ("may.csv", b"x", "text/csv")},
    )
    assert resp.status_code == status.HTTP_200_OK
    assert "Unknown account" in resp.text
    assert len(db_session.exec(select(Transaction)).all()) == 0  # nothing imported


def test_upload_unknown_importer_shows_error(
    auth_client: TestClient, db_session: Session, account: Account
):
    resp = auth_client.post(
        "/dashboard/upload",
        data={"account_id": str(account.id), "importer": "nope"},
        files={"file": ("may.csv", b"x", "text/csv")},
    )
    assert resp.status_code == status.HTTP_200_OK
    assert "Unknown importer" in resp.text


def test_upload_unparseable_file_shows_error(
    auth_client: TestClient, db_session: Session, account: Account
):
    from expense_analyzer.importers.base import ImporterError

    class BoomImporter:
        source = "Boom csv"

        def parse(self, data: bytes):
            raise ImporterError("line 7: bad amount")

    importer_registry.register("boom", BoomImporter())

    try:
        resp = auth_client.post(
            "/dashboard/upload",
            data={"account_id": str(account.id), "importer": "boom"},
            files={"file": ("bad.csv", b"x", "text/csv")},
        )
        assert resp.status_code == status.HTTP_200_OK
        assert "Could not parse the file" in resp.text
        assert "line 7: bad amount" in resp.text
        assert len(db_session.exec(select(Transaction)).all()) == 0
    finally:
        importer_registry._REGISTRY.pop("boom", None)


def test_categorize_rejects_non_numeric_category(auth_client: TestClient, db_session: Session):
    resp = auth_client.post(
        "/dashboard/transactions/1/categorize",
        data={"category_id": "abc", "scope": "private"},
        follow_redirects=False,
    )

    assert resp.status_code == status.HTTP_400_BAD_REQUEST


def test_categorize_rejects_unknown_category(
    auth_client: TestClient,
    db_session: Session,
    account: Account,
    fake_importer: str,
):
    auth_client.post(
        "/dashboard/upload",
        data={"account_id": str(account.id), "importer": fake_importer},
        files={"file": ("may.csv", b"x", "text/csv")},
    )
    tx = db_session.exec(select(Transaction)).first()
    resp = auth_client.post(
        f"/dashboard/transactions/{tx.id}/categorize",
        data={"category_id": "9999", "scope": "private"},
        follow_redirects=False,
    )

    assert resp.status_code == status.HTTP_404_NOT_FOUND


def test_categorize_unknown_transaction_404(auth_client: TestClient, db_session: Session):
    resp = auth_client.post(
        "/dashboard/transactions/12345/categorize",
        data={"category_id": "", "scope": "private"},
        follow_redirects=False,
    )

    assert resp.status_code == status.HTTP_404_NOT_FOUND


def test_member_cannot_take_over_another_members_account(
    client: TestClient, db_session: Session, make_account: Callable[..., Account]
):
    """A member may not move an account that belongs to someone else."""
    users.create_user(db_session, username="admin", name="Admin", password="pw123456")
    alice = users.create_user(db_session, username="alice", name="Alice", password="pw123456")
    bob = users.create_user(db_session, username="bob", name="Bob", password="pw123456")
    bobs = make_account(name="Bob mBank", owner_id=bob.id)
    client.post("/login", data={"username": "alice", "password": "pw123456"})

    resp = client.post(
        f"/dashboard/accounts/{bobs.id}/edit",
        data={"name": "Bob mBank", "type": "bank", "number": "", "owner_id": str(alice.id)},
    )
    db_session.expire_all()

    assert resp.status_code == status.HTTP_400_BAD_REQUEST
    assert db_session.get(Account, bobs.id).owner_id == bob.id  # still Bob's


def test_member_may_claim_a_shared_account_and_release_it(
    client: TestClient, db_session: Session, make_account: Callable[..., Account]
):
    """A member may claim an unowned account and release their own."""
    users.create_user(db_session, username="admin", name="Admin", password="pw123456")
    alice = users.create_user(db_session, username="alice", name="Alice", password="pw123456")
    acc = make_account(name="Spare")
    client.post("/login", data={"username": "alice", "password": "pw123456"})
    base = {"name": "Spare", "type": "bank", "number": ""}

    client.post(f"/dashboard/accounts/{acc.id}/edit", data=base | {"owner_id": str(alice.id)})
    db_session.expire_all()
    assert db_session.get(Account, acc.id).owner_id == alice.id

    client.post(f"/dashboard/accounts/{acc.id}/edit", data=base | {"owner_id": ""})
    db_session.expire_all()

    assert db_session.get(Account, acc.id).owner_id is None


def test_member_may_still_rename_another_members_account(
    client: TestClient, db_session: Session, make_account: Callable[..., Account]
):
    """Renaming another member's account still works — only moving ownership is gated."""
    users.create_user(db_session, username="admin", name="Admin", password="pw123456")
    users.create_user(db_session, username="alice", name="Alice", password="pw123456")
    bob = users.create_user(db_session, username="bob", name="Bob", password="pw123456")
    bobs = make_account(name="Bob mBank", owner_id=bob.id)
    client.post("/login", data={"username": "alice", "password": "pw123456"})

    client.post(
        f"/dashboard/accounts/{bobs.id}/edit",
        data={"name": "Bob mBank PLN", "type": "bank", "number": "", "owner_id": str(bob.id)},
    )
    db_session.expire_all()
    acc = db_session.get(Account, bobs.id)

    assert (acc.name, acc.owner_id) == ("Bob mBank PLN", bob.id)


def test_deactivating_a_member_does_not_freeze_their_account(
    client: TestClient, db_session: Session, make_account: Callable[..., Account]
):
    """An account whose owner was deactivated is still editable."""
    users.create_user(db_session, username="admin", name="Admin", password="pw123456")
    gone = users.create_user(db_session, username="gone", name="Gone", password="pw123456")
    acc = make_account(name="Gone mBank", owner_id=gone.id)
    gone.is_active = False
    db_session.add(gone)
    db_session.commit()
    client.post("/login", data={"username": "admin", "password": "pw123456"})

    resp = client.post(
        f"/dashboard/accounts/{acc.id}/edit",
        data={"name": "Gone mBank PLN", "type": "bank", "number": "", "owner_id": str(gone.id)},
        follow_redirects=False,
    )
    db_session.expire_all()
    fresh = db_session.get(Account, acc.id)

    assert resp.status_code == status.HTTP_303_SEE_OTHER
    assert (fresh.name, fresh.owner_id) == ("Gone mBank PLN", gone.id)


def test_cannot_hand_an_account_to_a_deactivated_member(
    client: TestClient, db_session: Session, make_account: Callable[..., Account]
):
    """...but nobody may newly hand an account to a deactivated member."""
    users.create_user(db_session, username="admin", name="Admin", password="pw123456")
    gone = users.create_user(db_session, username="gone", name="Gone", password="pw123456")
    acc = make_account(name="Spare")
    gone.is_active = False
    db_session.add(gone)
    db_session.commit()
    client.post("/login", data={"username": "admin", "password": "pw123456"})

    resp = client.post(
        f"/dashboard/accounts/{acc.id}/edit",
        data={"name": "Spare", "type": "bank", "number": "", "owner_id": str(gone.id)},
    )
    db_session.expire_all()

    assert resp.status_code == status.HTTP_400_BAD_REQUEST
    assert "deactivated" in resp.text
    assert db_session.get(Account, acc.id).owner_id is None
