"""My requests lists the employee's own requests; Review signs off or overturns a case."""

from __future__ import annotations

from streamlit.testing.v1 import AppTest

from kestrel.domain.models import Delivery
from kestrel.domain.requests import RequestStatus
from kestrel.service import Confirmed, Service
from tests.ui.conftest import DANA, MARCUS, PRIYA, ok, sign_in, texts

LAPTOP = Confirmed("LAP-14-STD", replacement=True, delivery=Delivery.OFFICE)


def marcus_asks_for_a_laptop(service: Service) -> str:
    form = service.read_request(MARCUS, "Please replace my standard laptop, it is slow.")
    view = service.submit(MARCUS, form.draft_id, LAPTOP)
    assert view.status is RequestStatus.AWAITING_SIGNOFF
    return view.request_number


def test_my_requests_lists_only_my_own(ui: AppTest, service: Service) -> None:
    number = marcus_asks_for_a_laptop(service)

    sign_in(ui, MARCUS)
    ok(ui.switch_page("views/my_requests.py").run())
    assert any(number in e.label for e in ui.expander)

    ui.sidebar.button(key="sign_in.out").click().run()
    sign_in(ui, PRIYA)
    ok(ui.switch_page("views/my_requests.py").run())
    assert not any(number in e.label for e in ui.expander)
    assert any("no requests" in t.lower() for t in texts(ui))


def test_a_reviewer_signs_off_a_denial_with_a_reason(ui: AppTest, service: Service) -> None:
    number = marcus_asks_for_a_laptop(service)
    sign_in(ui, DANA)
    ok(ui.switch_page("views/review.py").run())

    ui.radio(key=f"review.{number}.action").set_value("deny")
    ui.button(key=f"review.{number}.go").click().run()
    assert ui.error and "reason" in ui.error[0].value.lower()

    ui.text_input(key=f"review.{number}.note").input("Not due: bought 20 months ago.")
    ok(ui.button(key=f"review.{number}.go").click().run())

    (mine,) = service.my_requests(MARCUS)
    assert mine.status is RequestStatus.DENIED
    assert not any(number in e.label for e in ui.expander)


def test_an_empty_queue_says_so(ui: AppTest) -> None:
    sign_in(ui, DANA)
    ok(ui.switch_page("views/review.py").run())

    assert any("nothing to review" in t.lower() for t in texts(ui))
