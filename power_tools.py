"""Power Tools for EchoDriver (Phase 4).

Provides:
- Image Generation: `generate_and_save_image` (Google GenAI Imagen)
- Email Tools: `send_email_now`, `schedule_email` (SMTP + APScheduler)
- General Scheduler: `schedule_echo_task`, `list_scheduled_tasks`, `cancel_scheduled_task`
"""

from datetime import datetime
from email.message import EmailMessage
from pathlib import Path
import re
import smtplib
import uuid

from apscheduler.schedulers.background import BackgroundScheduler
from apscheduler.triggers.date import DateTrigger
from google import genai
from google.genai import types

from config import (
    DEFAULT_OUTPUT_DIR,
    GEMINI_API_KEY,
    IMAGEN_MODEL,
    IS_API_KEY_CONFIGURED,
    IS_SMTP_CONFIGURED,
    SMTP_HOST,
    SMTP_PASSWORD,
    SMTP_PORT,
    SMTP_USER,
)

# Shared BackgroundScheduler managed by FastAPI lifespan in main.py
scheduler = BackgroundScheduler()
_image_client: genai.Client | None = None


def start_scheduler() -> None:
    """Start APScheduler safely if not already running."""
    if not scheduler.running:
        scheduler.start()
        print("[EchoScheduler] BackgroundScheduler started.")


def shutdown_scheduler() -> None:
    """Shut down APScheduler cleanly on server exit."""
    if scheduler.running:
        scheduler.shutdown(wait=False)
        print("[EchoScheduler] BackgroundScheduler stopped.")


def _get_image_client() -> genai.Client:
    global _image_client
    if not IS_API_KEY_CONFIGURED:
        raise RuntimeError("GEMINI_API_KEY is not configured in .env.")
    if _image_client is None:
        _image_client = genai.Client(api_key=GEMINI_API_KEY)
    return _image_client


def _sanitize_filename(name: str) -> str:
    cleaned = re.sub(r"[^a-zA-Z0-9._-]+", "_", name.strip()).strip("._")
    if not cleaned:
        cleaned = f"echo_img_{datetime.now().strftime('%Y%m%d_%H%M%S')}"
    if not cleaned.lower().endswith((".png", ".jpg", ".jpeg")):
        cleaned = f"{cleaned}.png"
    return cleaned


def _parse_iso_datetime(run_at_iso: str) -> datetime:
    raw = (run_at_iso or "").strip()
    if not raw:
        raise ValueError("Empty date/time string provided.")
    # Handle trailing 'Z'
    if raw.endswith("Z"):
        raw = raw[:-1] + "+00:00"
    dt = datetime.fromisoformat(raw)
    return dt


def generate_and_save_image(prompt: str, filename: str = "") -> str:
    """Generate an image from a text prompt using Gemini/Imagen and save it locally.

    Args:
        prompt: Detailed description of the image to generate.
        filename: Optional output filename (saved inside DEFAULT_OUTPUT_DIR).
    """
    if not prompt or not prompt.strip():
        return "ERROR: Empty image prompt provided."

    try:
        client = _get_image_client()
        result = client.models.generate_images(
            model=IMAGEN_MODEL,
            prompt=prompt.strip(),
            config=types.GenerateImagesConfig(
                number_of_images=1,
                output_mime_type="image/png",
            ),
        )

        generated = getattr(result, "generated_images", None) or []
        if not generated:
            return "ERROR: No image was returned by the model."

        img_bytes = generated[0].image.image_bytes
        output_dir = Path(DEFAULT_OUTPUT_DIR)
        output_dir.mkdir(parents=True, exist_ok=True)
        out_path = output_dir / _sanitize_filename(filename or prompt[:32])
        out_path.write_bytes(img_bytes)

        return f"Image generated and saved to: {out_path.resolve()}"
    except Exception as exc:
        msg = str(exc)
        if any(k in msg.lower() for k in ("permission", "403", "404", "not found", "billing", "quota")):
            return (
                f"FALLBACK: Indha API key-la image generation ({IMAGEN_MODEL}) access enable aagala "
                f"or quota mudinjirukku. Google AI Studio-la Imagen access check pannunga! Details: {msg}"
            )
        return f"ERROR: Image generation failed: {msg}"


def send_email_now(to_email: str, subject: str, body: str) -> str:
    """Send an email immediately via SMTP using .env credentials.

    Args:
        to_email: Recipient email address.
        subject: Email subject line.
        body: Plain-text email body.
    """
    if not IS_SMTP_CONFIGURED:
        return (
            "ERROR: SMTP credentials not configured. "
            "Set SMTP_USER and SMTP_PASSWORD (Gmail App Password) inside EchoDriver/.env."
        )

    recipient = (to_email or "").strip()
    if not recipient or "@" not in recipient:
        return f"ERROR: Invalid recipient email '{to_email}'."

    msg = EmailMessage()
    msg["From"] = SMTP_USER
    msg["To"] = recipient
    msg["Subject"] = (subject or "(No Subject)").strip()
    msg.set_content(body or "")

    try:
        with smtplib.SMTP(SMTP_HOST, SMTP_PORT, timeout=20) as server:
            server.ehlo()
            server.starttls()
            server.ehlo()
            server.login(SMTP_USER, SMTP_PASSWORD)
            server.send_message(msg)
        return f"Email sent successfully to {recipient} (subject: '{msg['Subject']}')."
    except Exception as exc:
        return f"ERROR: Failed to send email: {exc}"


def _run_scheduled_email_job(to_email: str, subject: str, body: str) -> None:
    result = send_email_now(to_email=to_email, subject=subject, body=body)
    print(f"[EchoScheduler][Email] {result}")


def _run_scheduled_task_job(command_description: str) -> None:
    print(f"[EchoScheduler][Task Triggered] {datetime.now().isoformat()} — {command_description}")


def schedule_email(to_email: str, subject: str, body: str, run_at_iso: str) -> str:
    """Schedule an email to be sent automatically at an exact ISO date/time.

    Args:
        to_email: Recipient email address.
        subject: Email subject line.
        body: Plain-text email body.
        run_at_iso: ISO 8601 timestamp (e.g., '2026-12-24T09:00:00').
    """
    try:
        run_dt = _parse_iso_datetime(run_at_iso)
    except Exception as exc:
        return f"ERROR: Invalid ISO datetime '{run_at_iso}': {exc}"

    job_id = f"email_{uuid.uuid4().hex[:8]}"
    scheduler.add_job(
        _run_scheduled_email_job,
        trigger=DateTrigger(run_date=run_dt),
        id=job_id,
        name=f"Email to {to_email}: {subject}",
        kwargs={"to_email": to_email, "subject": subject, "body": body},
        replace_existing=True,
    )
    return (
        f"Scheduled email job_id='{job_id}' to {to_email} "
        f"(subject: '{subject}') at {run_dt.isoformat()}."
    )


def schedule_echo_task(command_description: str, run_at_iso: str) -> str:
    """Schedule any future reminder or Echo task at an ISO date/time.

    Args:
        command_description: What Echo should remind or do at the scheduled time.
        run_at_iso: ISO 8601 timestamp (e.g., '2026-12-24T10:30:00').
    """
    desc = (command_description or "").strip()
    if not desc:
        return "ERROR: Empty command_description provided."

    try:
        run_dt = _parse_iso_datetime(run_at_iso)
    except Exception as exc:
        return f"ERROR: Invalid ISO datetime '{run_at_iso}': {exc}"

    job_id = f"task_{uuid.uuid4().hex[:8]}"
    scheduler.add_job(
        _run_scheduled_task_job,
        trigger=DateTrigger(run_date=run_dt),
        id=job_id,
        name=desc,
        kwargs={"command_description": desc},
        replace_existing=True,
    )
    return f"Scheduled task job_id='{job_id}' at {run_dt.isoformat()}: '{desc}'."


def list_scheduled_tasks() -> str:
    """List all currently scheduled Echo jobs with ID, run time, and description."""
    jobs = scheduler.get_jobs()
    if not jobs:
        return "No scheduled tasks found."

    lines = []
    for job in sorted(jobs, key=lambda j: str(j.next_run_time or "")):
        run_time = job.next_run_time.isoformat() if job.next_run_time else "unknown"
        lines.append(f"- id={job.id} | run_at={run_time} | description={job.name}")
    return "\n".join(lines)


def cancel_scheduled_task(job_id: str) -> str:
    """Cancel a scheduled Echo task or email job by its job_id.

    Args:
        job_id: The ID returned when the job was scheduled or listed.
    """
    target_id = (job_id or "").strip()
    if not target_id:
        return "ERROR: Empty job_id provided."

    job = scheduler.get_job(target_id)
    if job is None:
        return f"ERROR: No scheduled job found with id='{target_id}'."

    scheduler.remove_job(target_id)
    return f"Cancelled scheduled job id='{target_id}' ({job.name})."


POWER_TOOLS = [
    generate_and_save_image,
    send_email_now,
    schedule_email,
    schedule_echo_task,
    list_scheduled_tasks,
    cancel_scheduled_task,
]
