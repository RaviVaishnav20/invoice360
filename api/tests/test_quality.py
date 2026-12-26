"""Local quality checks (S-6.1).

Fixtures are generated here: a made-up receipt photo, the same one blurred, and the same one in a
dark room (`tests.pipeline_helpers.receipt`).
"""

import io
import uuid
from collections.abc import Iterator

import pymupdf
import pytest
from fastapi.testclient import TestClient
from PIL import Image, ImageDraw, ImageFont
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.config import Settings, get_settings
from app.db import user_session
from app.models import Document, DocumentPage, DocumentStatus, Notification, User
from app.pipeline.quality import (
    BLURRY,
    TOO_BRIGHT,
    TOO_DARK,
    TOO_SMALL,
    UNCLEAR_NOTIFICATION,
    Grade,
    Metrics,
    PageToGrade,
    UnreadablePage,
    grade,
    grade_pages,
    measure,
    notify_unclear,
    quality_document,
    rejection_message,
    unclear_notice,
)
from tests.helpers import make_user, signed_in
from tests.pipeline_helpers import events_of, receipt, skip_quality_gate, status_of, upload

SHARP = receipt()
BLURRED = receipt(blur=6)
DARK = receipt(light=0.12)


@pytest.fixture
def settings() -> Settings:
    return get_settings()


def ok_metrics(**changes: float) -> Metrics:
    values: dict[str, float] = {
        "blur": 500.0,
        "brightness": 160.0,
        "contrast": 60.0,
        "short_edge": 1200,
    }
    values.update(changes)
    return Metrics(
        blur=values["blur"],
        brightness=values["brightness"],
        contrast=values["contrast"],
        short_edge=int(values["short_edge"]),
    )


# --- Measuring and grading ---


def test_a_sharp_receipt_passes(settings: Settings) -> None:
    result = grade(measure(SHARP), settings)
    assert result.grade == Grade.PASS, result.as_json()
    assert result.reason is None and result.issues == {}


def test_a_blurred_receipt_fails_as_blurry(settings: Settings) -> None:
    sharp, blurred = measure(SHARP), measure(BLURRED)
    assert blurred.blur < sharp.blur / 10
    result = grade(blurred, settings)
    assert (result.grade, result.reason) == (Grade.FAIL, BLURRY), result.as_json()


def test_a_dark_receipt_fails_as_too_dark(settings: Settings) -> None:
    result = grade(measure(DARK), settings)
    assert (result.grade, result.reason) == (Grade.FAIL, TOO_DARK), result.as_json()


def test_blur_does_not_depend_on_the_photo_size() -> None:
    small = measure(receipt((900, 1200)))
    large = measure(receipt((1800, 2400)))
    # Both are measured at a 1000px long edge, so their scores are of the same order.
    assert 0.3 < large.blur / small.blur < 3


@pytest.mark.parametrize(
    ("changes", "code", "expected"),
    [
        ({"short_edge": 299}, TOO_SMALL, Grade.FAIL),
        ({"short_edge": 599}, TOO_SMALL, Grade.BORDERLINE),
        ({"short_edge": 600}, None, Grade.PASS),
        ({"blur": 39}, BLURRY, Grade.FAIL),
        ({"blur": 99}, BLURRY, Grade.BORDERLINE),
        ({"brightness": 39}, TOO_DARK, Grade.FAIL),
        ({"brightness": 69}, TOO_DARK, Grade.BORDERLINE),
        ({"brightness": 246}, TOO_BRIGHT, Grade.BORDERLINE),  # sharp, normal contrast
        ({"brightness": 246, "blur": 99}, TOO_BRIGHT, Grade.FAIL),
        ({"brightness": 246, "contrast": 19}, TOO_BRIGHT, Grade.FAIL),
        ({"brightness": 231}, TOO_BRIGHT, Grade.BORDERLINE),
        ({"contrast": 9, "brightness": 100}, TOO_DARK, Grade.FAIL),
        ({"contrast": 9, "brightness": 200}, TOO_BRIGHT, Grade.FAIL),
        ({"contrast": 15, "brightness": 200}, TOO_BRIGHT, Grade.BORDERLINE),
    ],
)
def test_each_check_has_a_fail_and_a_borderline_level(
    settings: Settings, changes: dict[str, float], code: str | None, expected: Grade
) -> None:
    result = grade(ok_metrics(**changes), settings)
    assert (result.grade, result.reason) == (expected, code)


def test_a_clean_white_scan_is_not_rejected_as_too_bright(settings: Settings) -> None:
    # A clean A4 invoice saved as an image-only PDF: mostly white, very sharp, normal contrast.
    clean = Metrics(blur=3253.6, brightness=248.6, contrast=25.8, short_edge=1653)
    result = grade(clean, settings)
    assert (result.grade, result.reason) == (Grade.BORDERLINE, TOO_BRIGHT)
    # The same brightness washed out (glare): low contrast and soft edges still fail.
    glare = Metrics(blur=60.0, brightness=248.6, contrast=12.0, short_edge=1653)
    assert (grade(glare, settings).grade, grade(glare, settings).reason) == (
        Grade.FAIL,
        TOO_BRIGHT,
    )


# A browser's footer page ("2/2") and a sparse scanned contract page, as measured on real
# samples (S-34.14).
BLANK = Metrics(blur=24.0, brightness=254.0, contrast=4.4, short_edge=1653)
SPARSE_SCAN = Metrics(blur=577.0, brightness=250.0, contrast=16.4, short_edge=1584)


def test_a_blank_pdf_page_is_skipped_when_another_page_is_not_blank(settings: Settings) -> None:
    text_page = PageToGrade(ok_metrics(), rendered=True, pdf_page=True)
    footer = PageToGrade(BLANK, rendered=False, pdf_page=True)
    first, last = grade_pages([text_page, footer], settings)
    assert first.grade == Grade.PASS
    assert (last.grade, last.blank, last.issues) == (Grade.PASS, True, {})
    assert last.as_json()["blank"] is True


def test_a_pdf_of_only_blank_pages_still_fails(settings: Settings) -> None:
    footer = PageToGrade(BLANK, rendered=False, pdf_page=True)
    grades = grade_pages([footer, footer], settings)
    assert [(g.grade, g.reason, g.blank) for g in grades] == [(Grade.FAIL, TOO_BRIGHT, False)] * 2


def test_a_blank_photo_is_not_skipped(settings: Settings) -> None:
    # Only PDF pages can be blank pages: a washed-out photo still fails.
    photo = PageToGrade(ok_metrics(), rendered=False, pdf_page=False)
    white = PageToGrade(BLANK, rendered=False, pdf_page=False)
    assert grade_pages([photo, white], settings)[1].grade == Grade.FAIL


def test_a_blank_page_is_still_checked_for_size(settings: Settings) -> None:
    text_page = PageToGrade(ok_metrics(), rendered=True, pdf_page=True)
    tiny = PageToGrade(
        Metrics(
            blur=BLANK.blur, brightness=BLANK.brightness, contrast=BLANK.contrast, short_edge=200
        ),
        rendered=False,
        pdf_page=True,
    )
    assert grade_pages([text_page, tiny], settings)[1].reason == TOO_SMALL


def test_a_sharp_sparse_scanned_pdf_page_is_only_borderline(settings: Settings) -> None:
    # No glare inside a PDF: sharp with some ink is a clean page with little on it.
    assert grade(SPARSE_SCAN, settings, pdf_page=True).grade == Grade.BORDERLINE
    # The same numbers from a camera may be glare, and still fail.
    assert grade(SPARSE_SCAN, settings).grade == Grade.FAIL
    # A soft, washed-out scanned page still fails.
    soft = Metrics(blur=60.0, brightness=250.0, contrast=12.0, short_edge=1584)
    assert grade(soft, settings, pdf_page=True).grade == Grade.FAIL


def test_the_blank_threshold_is_a_setting_below_the_contrast_fail() -> None:
    assert Settings(quality_blank_contrast=3.0).quality_blank_contrast == 3.0
    with pytest.raises(ValueError, match="QUALITY_BLANK_CONTRAST"):
        Settings(quality_blank_contrast=15.0)


def test_the_first_failing_check_is_the_reason_and_all_are_recorded(settings: Settings) -> None:
    # Lighting comes first: a dark photo also has weak edges, and needs light, not a steady hand.
    result = grade(ok_metrics(blur=5, brightness=20), settings)
    assert result.reason == TOO_DARK
    assert result.as_json()["issues"] == {TOO_DARK: "fail", BLURRY: "fail"}


def test_a_failure_outranks_a_borderline(settings: Settings) -> None:
    result = grade(ok_metrics(short_edge=500, brightness=20), settings)
    assert (result.grade, result.reason) == (Grade.FAIL, TOO_DARK)


def test_screenshots_skip_the_blur_and_lighting_checks(settings: Settings) -> None:
    # A blank dark-mode screenshot: no edges, dark, no contrast. Only its size is checked.
    result = grade(ok_metrics(blur=0, brightness=20, contrast=2), settings, rendered=True)
    assert result.grade == Grade.PASS
    assert result.as_json()["skipped"] == ["blur", "lighting"]
    small = grade(ok_metrics(short_edge=200), settings, rendered=True)
    assert (small.grade, small.reason) == (Grade.FAIL, TOO_SMALL)


def test_thresholds_are_settings(settings: Settings) -> None:
    metrics = measure(BLURRED)
    lenient = settings.model_copy(update={"quality_blur_fail": 0.0, "quality_blur_borderline": 0.0})
    assert grade(metrics, settings).issues[BLURRY] == Grade.FAIL
    assert BLURRY not in grade(metrics, lenient).issues


def test_thresholds_must_be_in_order() -> None:
    with pytest.raises(ValueError, match="QUALITY_BLUR_FAIL"):
        thresholds = {"quality_blur_fail": 200, "quality_blur_borderline": 100}
        Settings.model_validate({**get_settings().model_dump(), **thresholds})


def test_an_undecodable_page_raises() -> None:
    with pytest.raises(UnreadablePage):
        measure(b"not an image")


def test_the_message_names_failing_pages_only_for_several_pages() -> None:
    assert rejection_message(BLURRY, [1], 1) == "Too blurry — hold steady and retake"
    assert rejection_message(BLURRY, [2], 3) == "Too blurry — hold steady and retake (page 2)"
    assert rejection_message(TOO_DARK, [1, 3], 3) == "Too dark — add light and retake (pages 1, 3)"


# --- The quality stage ---


@pytest.fixture
def asha(db: Session) -> User:
    return make_user(db)


@pytest.fixture
def asha_client(asha: User) -> Iterator[TestClient]:
    with signed_in(asha.email) as c:
        yield c


def document_of(user_id: uuid.UUID, document_id: uuid.UUID) -> Document:
    with user_session(user_id) as db:
        return db.scalars(select(Document).where(Document.id == document_id)).one()


def page_quality(user_id: uuid.UUID, document_id: uuid.UUID) -> list[dict[str, object] | None]:
    with user_session(user_id) as db:
        return list(
            db.scalars(
                select(DocumentPage.quality)
                .where(DocumentPage.document_id == document_id)
                .order_by(DocumentPage.page_no)
            )
        )


def test_a_sharp_photo_passes_the_stage(asha: User, asha_client: TestClient) -> None:
    document_id = upload(asha_client, SHARP, "receipt.jpg")
    assert status_of(asha.id, document_id) == DocumentStatus.PROCESSED
    document = document_of(asha.id, document_id)
    assert document.quality == {
        "grade": "pass",
        "reason": None,
        "failed_pages": [],
        "borderline_pages": [],
    }
    assert document.rejection_reason is None
    [page] = page_quality(asha.id, document_id)
    assert page is not None and page["grade"] == "pass"


def test_a_blurry_photo_is_unclear_with_a_reason(asha: User, asha_client: TestClient) -> None:
    document_id = upload(asha_client, BLURRED, "shaky.jpg")
    assert status_of(asha.id, document_id) == DocumentStatus.UNCLEAR_IMAGE

    detail = asha_client.get(f"/documents/{document_id}").json()
    assert detail["rejection_reason"] == "Too blurry — hold steady and retake"
    assert detail["events"][-1]["from_status"] == "quality"
    assert detail["events"][-1]["details"] == {
        "stage": "quality",
        "reason": BLURRY,
        "failed_pages": [1],
    }
    assert document_of(asha.id, document_id).quality == {
        "grade": "fail",
        "reason": BLURRY,
        "failed_pages": [1],
        "borderline_pages": [],
    }


def test_a_combined_upload_records_the_failing_pages(asha: User, asha_client: TestClient) -> None:
    files = [
        ("files", (f"p{n}.jpg", data, "image/jpeg"))
        for n, data in enumerate((SHARP, DARK, receipt(size=(500, 700))), start=1)
    ]
    response = asha_client.post("/documents", files=files, data={"combine": "true"})
    document_id = uuid.UUID(response.json()["results"][0]["document_id"])

    assert status_of(asha.id, document_id) == DocumentStatus.UNCLEAR_IMAGE
    document = document_of(asha.id, document_id)
    assert document.quality == {
        "grade": "fail",
        "reason": TOO_DARK,
        "failed_pages": [2],
        "borderline_pages": [3],  # 500px wide: too small, but not by much
    }
    assert document.rejection_reason == "Too dark — add light and retake (page 2)"
    grades = [q["grade"] if q else None for q in page_quality(asha.id, document_id)]
    assert grades == ["pass", "fail", "borderline"]


def test_a_borderline_page_continues_flagged(asha: User, asha_client: TestClient) -> None:
    document_id = upload(asha_client, receipt(size=(500, 700)), "small.jpg")
    assert status_of(asha.id, document_id) == DocumentStatus.PROCESSED
    quality = document_of(asha.id, document_id).quality
    assert quality is not None and quality["borderline_pages"] == [1]
    assert quality["grade"] == "borderline"


def test_a_screenshot_skips_the_blur_check(asha: User, asha_client: TestClient) -> None:
    # A soft PNG screenshot would fail as blurry if it were a photo.
    document_id = upload(asha_client, receipt((1080, 1920), "PNG", blur=6), "Screenshot.png")
    assert status_of(asha.id, document_id) == DocumentStatus.PROCESSED
    [page] = page_quality(asha.id, document_id)
    assert page is not None and page["skipped"] == ["blur", "lighting"]


def printed_email_pdf() -> bytes:
    """An email printed to PDF from a browser: two pages of text, then a page with only the page
    number in its corner (S-34.14)."""
    pdf = pymupdf.open()
    for page_no in (1, 2):
        page = pdf.new_page(width=595, height=842)
        for n in range(30):
            page.insert_text(
                (50, 60 + 24 * n), f"Order line {page_no}-{n}: item AED {n}.50", fontsize=12
            )
    pdf.new_page(width=595, height=842).insert_text((520, 820), "3/3", fontsize=8)
    data: bytes = pdf.tobytes()
    pdf.close()
    return data


def test_an_email_printed_to_pdf_passes_the_stage(asha: User, asha_client: TestClient) -> None:
    document_id = upload(asha_client, printed_email_pdf(), "email.pdf")
    assert status_of(asha.id, document_id) != DocumentStatus.UNCLEAR_IMAGE
    quality = document_of(asha.id, document_id).quality
    assert quality is not None and quality["grade"] == "pass"
    *_, footer = page_quality(asha.id, document_id)
    assert footer is not None and footer["blank"] is True


def ios_screenshot_label() -> Image.Exif:
    """What iOS writes into a screenshot, cropped or not: no camera tags, a "Screenshot" label."""
    exif = Image.Exif()
    exif[0x010E] = "Screenshot"  # ImageDescription
    exif.get_ifd(0x8769)[0x9286] = b"ASCII\x00\x00\x00Screenshot"  # UserComment
    return exif


def sparse_invoice(exif: Image.Exif | None = None) -> bytes:
    """A cropped iPhone screenshot of an e-invoice, saved as JPEG: 1170 wide but not a phone
    screen's shape, mostly white, with a few short lines of crisp text."""
    image = Image.new("RGB", (1170, 1826), (255, 255, 255))
    draw = ImageDraw.Draw(image)
    font = ImageFont.load_default(size=28)
    for row in range(8):
        text = f"ITEM {row:03d}   QTY 1   AED {row * 13 % 97:>3}.50"
        draw.text((90, 400 + row * 40), text, fill=(40, 40, 40), font=font)
    out = io.BytesIO()
    extra = {"exif": exif.tobytes()} if exif is not None else {}
    image.save(out, "JPEG", quality=90, **extra)
    return out.getvalue()


def test_a_cropped_white_iphone_screenshot_is_not_too_bright(
    asha: User, asha_client: TestClient
) -> None:
    # As a photo, the white page fails as too bright (its sparse text gives low contrast).
    unlabelled = upload(asha_client, sparse_invoice())
    assert status_of(asha.id, unlabelled) == DocumentStatus.UNCLEAR_IMAGE

    # iOS labels it "Screenshot" in its EXIF, so it's a screenshot: lighting isn't checked.
    labelled = upload(asha_client, sparse_invoice(ios_screenshot_label()))
    assert status_of(asha.id, labelled) == DocumentStatus.PROCESSED
    [page] = page_quality(asha.id, labelled)
    assert page is not None and page["skipped"] == ["blur", "lighting"]


def test_uploading_a_stopped_file_again_runs_it_again(
    monkeypatch: pytest.MonkeyPatch, asha: User, asha_client: TestClient
) -> None:
    first = upload(asha_client, BLURRED, "shaky.jpg")
    assert status_of(asha.id, first) == DocumentStatus.UNCLEAR_IMAGE

    # The app changed since (here: no quality gate), and the user uploads the same file again.
    skip_quality_gate(monkeypatch)
    response = asha_client.post(
        "/documents", files=[("files", ("shaky.jpg", BLURRED, "application/octet-stream"))]
    )
    assert response.status_code == 201, response.text
    [result] = response.json()["results"]
    assert result["status"] == "stored"
    assert result["document_id"] == str(first)  # the same document, not a copy
    assert result["duplicate_of"] is None

    assert status_of(asha.id, first) == DocumentStatus.PROCESSED
    detail = asha_client.get(f"/documents/{first}").json()
    assert detail["rejection_reason"] is None
    again = [e for e in detail["events"] if e["details"] == {"action": "uploaded_again"}]
    assert [(e["from_status"], e["to_status"]) for e in again] == [("unclear_image", "queued")]
    with user_session(asha.id) as db:
        count = db.scalar(select(func.count()).select_from(Document))
    assert count == 1


def test_uploading_a_processed_file_again_is_still_a_duplicate(
    asha: User, asha_client: TestClient
) -> None:
    first = upload(asha_client, SHARP, "bill.jpg")
    assert status_of(asha.id, first) == DocumentStatus.PROCESSED
    response = asha_client.post(
        "/documents", files=[("files", ("bill.jpg", SHARP, "application/octet-stream"))]
    )
    [result] = response.json()["results"]
    assert (result["status"], result["duplicate_of"]) == ("duplicate", str(first))


def test_running_the_stage_again_gives_the_same_result(asha: User, asha_client: TestClient) -> None:
    pages = (SHARP, receipt(size=(500, 700)))
    files = [("files", (f"p{n}.jpg", d, "image/jpeg")) for n, d in enumerate(pages, start=1)]
    response = asha_client.post("/documents", files=files, data={"combine": "true"})
    document_id = uuid.UUID(response.json()["results"][0]["document_id"])
    before = page_quality(asha.id, document_id)
    events = len(events_of(asha.id, document_id))

    with user_session(asha.id) as db:
        document = db.scalars(select(Document).where(Document.id == document_id)).one()
        quality_document(db, document)
        db.commit()

    assert page_quality(asha.id, document_id) == before
    assert len(events_of(asha.id, document_id)) == events


# --- The notification for a document that failed (S-16.3) ---


def unclear_notifications(user_id: uuid.UUID) -> list[Notification]:
    with user_session(user_id) as db:
        return list(
            db.scalars(
                select(Notification)
                .where(Notification.type == UNCLEAR_NOTIFICATION)
                .order_by(Notification.created_at)
            )
        )


def test_a_combined_upload_with_a_bad_page_notifies_retake_page_n(
    asha: User, asha_client: TestClient
) -> None:
    files = [
        ("files", (f"p{n}.jpg", data, "image/jpeg"))
        for n, data in enumerate((SHARP, BLURRED, SHARP), start=1)
    ]
    response = asha_client.post("/documents", files=files, data={"combine": "true"})
    document_id = uuid.UUID(response.json()["results"][0]["document_id"])

    [notice] = unclear_notifications(asha.id)
    assert notice.title == "Retake page 2"
    assert notice.link == f"/scan?document={document_id}&retake=2"
    assert notice.body == "Too blurry — hold steady and retake (page 2)"
    # The bell shows it, with a link the API accepts.
    items = asha_client.get("/notifications").json()["items"]
    assert any(i["link"] == notice.link for i in items)


def test_a_single_blurry_photo_notifies_with_a_link_to_the_document(
    asha: User, asha_client: TestClient
) -> None:
    document_id = upload(asha_client, BLURRED, "shaky.jpg")
    [notice] = unclear_notifications(asha.id)
    assert notice.title == "Photo unclear — retake it"
    assert notice.link == f"/scan?document={document_id}"


def test_a_photo_that_passes_sends_no_notification(asha: User, asha_client: TestClient) -> None:
    upload(asha_client, SHARP, "receipt.jpg")
    assert unclear_notifications(asha.id) == []


def test_running_a_failed_stage_again_adds_no_second_unread_notification(
    asha: User, asha_client: TestClient
) -> None:
    document_id = upload(asha_client, BLURRED, "shaky.jpg")
    with user_session(asha.id) as db:
        document = db.scalars(select(Document).where(Document.id == document_id)).one()
        notify_unclear(db, document, [1], combined=False)
        db.commit()
    assert len(unclear_notifications(asha.id)) == 1

    # Once read, a new failure is news again.
    [notice] = unclear_notifications(asha.id)
    asha_client.post(f"/notifications/{notice.id}/read")
    with user_session(asha.id) as db:
        document = db.scalars(select(Document).where(Document.id == document_id)).one()
        notify_unclear(db, document, [1], combined=False)
        db.commit()
    assert len(unclear_notifications(asha.id)) == 2


def test_the_notice_names_every_failed_page_and_opens_the_first() -> None:
    document_id = uuid.uuid4()
    assert unclear_notice(document_id, [2, 3], combined=True) == (
        "Retake pages 2, 3",
        f"/scan?document={document_id}&retake=2",
    )
    assert unclear_notice(document_id, [2], combined=False) == (
        "Photo unclear — retake it",
        f"/scan?document={document_id}",
    )
