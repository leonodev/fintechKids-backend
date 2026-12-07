from __future__ import annotations

import html
import logging

import httpx

from app.core.config import settings
from app.core.errors import AppHTTPException, ErrorCode

logger = logging.getLogger(__name__)

RESEND_EMAILS_URL = "https://api.resend.com/emails"


def _build_recovery_email_html(
    family_name: str,
    recovery_code: str,
    expires_in_minutes: int,
) -> str:
    """Build a clean transactional HTML email for the 6-digit recovery code."""
    safe_family = html.escape(family_name or "Family")
    safe_code = html.escape(recovery_code)
    return (
        "<!DOCTYPE html>"
        "<html lang=\"en\">"
        "<body style=\"font-family: -apple-system, BlinkMacSystemFont, 'Segoe UI', Roboto, sans-serif; "
        "background-color: #f6f8fb; margin: 0; padding: 24px; color: #1f2937;\">"
        "<div style=\"max-width: 480px; margin: 0 auto; background: #ffffff; border-radius: 12px; "
        "padding: 32px; border: 1px solid #e5e7eb;\">"
        "<h2 style=\"margin: 0 0 12px; color: #111827;\">FintechKids Password Recovery</h2>"
        f"<p style=\"margin: 0 0 16px; line-height: 1.5;\">Hello <strong>{safe_family}</strong>,</p>"
        "<p style=\"margin: 0 0 20px; line-height: 1.5;\">"
        "Use the 6-digit verification code below to reset your parent account password:"
        "</p>"
        "<div style=\"text-align: center; margin: 24px 0;\">"
        f"<span style=\"display: inline-block; font-size: 32px; font-weight: 700; letter-spacing: 6px; "
        f"padding: 14px 24px; background: #f3f4f6; border-radius: 8px; color: #111827;\">{safe_code}</span>"
        "</div>"
        f"<p style=\"margin: 0 0 12px; font-size: 14px; color: #4b5563;\">"
        f"This code expires in <strong>{expires_in_minutes} minutes</strong>."
        "</p>"
        "<p style=\"margin: 0; font-size: 13px; color: #6b7280;\">"
        "If you did not request a password reset, you can safely ignore this email."
        "</p>"
        "</div>"
        "</body>"
        "</html>"
    )


def _post_resend_email(api_key: str, payload: dict) -> httpx.Response:
    """Dispatch an email payload to Resend's HTTPS API."""
    return httpx.post(
        RESEND_EMAILS_URL,
        headers={
            "Authorization": f"Bearer {api_key}",
            "Content-Type": "application/json",
        },
        json=payload,
        timeout=settings.EMAIL_TIMEOUT_SECONDS,
    )


def _build_golden_ticket_html(
    recipient_name: str,
    task_description: str,
    reward_name: str,
    formatted_date: str,
    barcode_url: str,
    ticket_code: str,
) -> str:
    """Build the Golden Ticket HTML email sent to the parent when a reward is redeemed."""
    safe_recipient = html.escape(recipient_name, quote=True)
    safe_task = html.escape(task_description, quote=True)
    safe_reward = html.escape(reward_name, quote=True)
    safe_date = html.escape(formatted_date, quote=True)
    safe_barcode = html.escape(barcode_url, quote=True)
    safe_ticket = html.escape(ticket_code, quote=True)
    expiration_text = "It Does Not Expire"

    return (
        "<!DOCTYPE html>"
        "<html>"
        "<body style=\"margin: 0; padding: 20px; background-color: #1a1a2e; font-family: sans-serif;\">"
        "<div style=\"max-width: 320px; margin: 0 auto; "
        "background: linear-gradient(135deg, #FFF0A0 0%, #D4A017 50%, #A0760A 100%); "
        "padding: 25px; border-radius: 20px; border: 3px solid #3A2200; text-align: center; color: #4A3000;\">"
        "<p style=\"font-size: 12px; font-weight: 800; letter-spacing: 1.5px; margin: 0 0 10px 0;\">"
        "FINTECHKIDS PRESENT:</p>"
        "<h1 style=\"font-size: 24px; font-weight: 900; margin: 0 0 15px 0; line-height: 1.1;\">"
        "&iexcl;TICKET GOLDEN<br>OF REWARD!</h1>"
        "<div style=\"background: rgba(255, 255, 255, 0.8); border: 1.5px solid rgba(58, 34, 0, 0.5); "
        "border-radius: 10px; padding: 15px; text-align: center;\">"
        "<p style=\"font-size: 10px; font-weight: 600; color: rgba(74, 48, 0, 0.6); margin: 0;\">FOR:</p>"
        f"<p style=\"font-size: 18px; font-weight: 800; margin: 4px 0;\">{safe_recipient}</p>"
        "<div style=\"height: 1px; background: rgba(74, 48, 0, 0.15); margin: 10px 5px;\"></div>"
        "<p style=\"font-size: 10px; font-weight: 600; color: rgba(74, 48, 0, 0.6); margin: 0;\">BY COMPLETED:</p>"
        f"<p style=\"font-size: 14px; font-weight: 800; margin: 4px 0;\">{safe_task}</p>"
        "<div style=\"height: 1px; background: rgba(74, 48, 0, 0.15); margin: 10px 5px;\"></div>"
        "<p style=\"font-size: 10px; font-weight: 600; color: rgba(74, 48, 0, 0.6); margin: 0;\">REWARD SELECTED:</p>"
        f"<p style=\"font-size: 18px; font-weight: 800; margin: 4px 0;\">{safe_reward} &#127873;</p>"
        "<div style=\"height: 1px; background: rgba(74, 48, 0, 0.15); margin: 10px 5px;\"></div>"
        f"<p style=\"font-size: 9px; font-weight: 700; margin: 5px 0 2px 0;\">{safe_date}</p>"
        f"<p style=\"font-size: 10px; font-weight: 700; margin: 0 0 8px 0;\">VALID UNTIL: {expiration_text}</p>"
        "<div style=\"margin-top: 10px; border-top: 1px dashed #4A3000; padding-top: 10px;\">"
        f"<img src=\"{safe_barcode}\" alt=\"Barcode\" style=\"width: 100%; height: auto; max-height: 40px; border-radius: 2px;\">"
        f"<p style=\"font-size: 9px; font-family: monospace; letter-spacing: 2px; margin-top: 5px;\">{safe_ticket}</p>"
        "</div>"
        "</div>"
        "</div>"
        "</body>"
        "</html>"
    )


def send_password_recovery_email(
    to_email: str,
    recovery_code: str,
    family_name: str,
    expires_in_minutes: int,
) -> bool:
    """Send the 6-digit password recovery email via Resend HTTPS API.

    Returns True when an email was dispatched via Resend, or False when running
    in non-production environments without RESEND_API_KEY configured.
    Raises AppHTTPException in production if unconfigured or when Resend rejects/fails.
    """
    api_key = settings.RESEND_API_KEY.strip()
    is_production = settings.ENVIRONMENT.strip().lower() == "production"

    if not api_key:
        if is_production:
            logger.error("RESEND_API_KEY is missing in production; cannot send recovery email.")
            raise AppHTTPException(error_code=ErrorCode.EMAIL_SERVICE_NOT_CONFIGURED)
        logger.info("RESEND_API_KEY not configured in %s; skipping external email delivery.", settings.ENVIRONMENT)
        return False

    payload = {
        "from": settings.EMAIL_FROM,
        "to": [to_email],
        "subject": "FintechKids - Password Recovery Code",
        "html": _build_recovery_email_html(
            family_name=family_name,
            recovery_code=recovery_code,
            expires_in_minutes=expires_in_minutes,
        ),
        "text": (
            f"Hello {family_name or 'Family'},\n\n"
            f"Your FintechKids 6-digit password recovery code is: {recovery_code}\n"
            f"This code expires in {expires_in_minutes} minutes.\n\n"
            "If you did not request a password reset, you can safely ignore this email."
        ),
    }

    try:
        response = _post_resend_email(api_key, payload)
    except httpx.HTTPError as exc:
        logger.error("Resend HTTP request error while sending recovery email to %s: %s", to_email, exc)
        raise AppHTTPException(error_code=ErrorCode.EMAIL_DELIVERY_FAILED) from exc

    if response.status_code >= 400:
        logger.error(
            "Resend API rejected recovery email to %s with status %s: %s",
            to_email,
            response.status_code,
            response.text,
        )
        raise AppHTTPException(error_code=ErrorCode.EMAIL_DELIVERY_FAILED)

    return True


def send_golden_ticket_email(
    to_email: str,
    recipient_name: str,
    task_description: str,
    reward_name: str,
    ticket_code: str,
    formatted_date: str,
    barcode_url: str,
) -> bool:
    """Send the Golden Ticket reward email to the parent without blocking DB persistence on delivery issues."""
    api_key = settings.RESEND_API_KEY.strip()
    if not api_key:
        logger.info(
            "RESEND_API_KEY not configured in %s; skipping Golden Ticket email for %s.",
            settings.ENVIRONMENT,
            ticket_code,
        )
        return False

    payload = {
        "from": settings.EMAIL_FROM,
        "to": [to_email],
        "subject": f"Congratulations {recipient_name}! You have a Golden Ticket",
        "html": _build_golden_ticket_html(
            recipient_name=recipient_name,
            task_description=task_description,
            reward_name=reward_name,
            formatted_date=formatted_date,
            barcode_url=barcode_url,
            ticket_code=ticket_code,
        ),
        "text": (
            f"FINTECHKIDS PRESENT: TICKET GOLDEN OF REWARD!\n\n"
            f"FOR: {recipient_name}\n"
            f"BY COMPLETED: {task_description}\n"
            f"REWARD SELECTED: {reward_name}\n"
            f"{formatted_date}\n"
            f"VALID UNTIL: It Does Not Expire\n"
            f"TICKET CODE: {ticket_code}\n"
        ),
    }

    try:
        response = _post_resend_email(api_key, payload)
    except httpx.HTTPError as exc:
        logger.error("Resend HTTP error while sending Golden Ticket %s to %s: %s", ticket_code, to_email, exc)
        return False

    if response.status_code >= 400:
        logger.error(
            "Resend API rejected Golden Ticket %s to %s with status %s: %s",
            ticket_code,
            to_email,
            response.status_code,
            response.text,
        )
        return False

    return True
