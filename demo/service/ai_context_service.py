"""Role-scoped, PII-minimized operational context and AI Assist orchestration."""

import json
from decimal import Decimal

from django.db.models import Count, Q, Sum
from django.db.models.functions import Coalesce
from django.utils import timezone
from rest_framework.exceptions import PermissionDenied, ValidationError

from core.helpers.errors import EnvelopeError
from core.helpers.permissions import (
    BUSINESS_MANAGER,
    PRINCIPAL,
    REGISTRAR,
    ROLE_ORDER,
    TEACHER,
    VP_INSTRUCTION,
    VP_STUDENT_AFFAIRS,
)
from core.integrations.ai_adapter import (
    AiNotConfiguredError,
    AiProviderError,
    ai_configured,
    ai_model,
    ai_provider,
    generate_completion,
)
from core.integrations.sms_adapter import sms_segment_count
from core.models import RoleMembership
from core.service.audit_service import write_audit_event
from demo.models import (
    AdmissionApplicant,
    Announcement,
    AttendanceRecord,
    BusRoute,
    Campus,
    Division,
    ExamClearance,
    LibraryBook,
    LibraryLoan,
    LibraryMaterial,
    ParentInquiry,
    SchoolConfig,
    SmsWallet,
    StaffProfile,
    Student,
    StudentBusAssignment,
    StudentInvoice,
    TermSummary,
    WaecCandidate,
)
from demo.service import student_service as students
from demo.service import timetable_service as timetable
from demo.service.attendance_service import PRESENT_LIKE, ROSTER_STATUSES

AI_ASSIST_ROLES = frozenset(
    {
        PRINCIPAL,
        REGISTRAR,
        VP_INSTRUCTION,
        VP_STUDENT_AFFAIRS,
        BUSINESS_MANAGER,
        TEACHER,
    }
)
ACADEMIC_AI_ROLES = frozenset(
    {
        PRINCIPAL,
        REGISTRAR,
        VP_INSTRUCTION,
        VP_STUDENT_AFFAIRS,
        TEACHER,
    }
)
FINANCE_AI_ROLES = frozenset({PRINCIPAL, BUSINESS_MANAGER})
ADMISSIONS_AI_ROLES = frozenset({PRINCIPAL, REGISTRAR, BUSINESS_MANAGER})

MAX_PROMPT_CHARS = 1000
MAX_HISTORY_MESSAGES = 6
MAX_HISTORY_CONTENT_CHARS = 2000
HIGH_ABSENCE_DAYS = 3

ACTION_DAILY_BRIEFING = "daily_briefing"
ACTION_DRAFT_PARENT_NOTICE = "draft_parent_notice"
ACTION_AT_RISK_SUMMARY = "at_risk_summary"
ACTION_CUSTOM_QUERY = "custom_query"

ALL_ACTIONS = (
    ACTION_DAILY_BRIEFING,
    ACTION_DRAFT_PARENT_NOTICE,
    ACTION_AT_RISK_SUMMARY,
    ACTION_CUSTOM_QUERY,
)


def _roles(memberships):
    return {row.role for row in memberships}


def primary_ai_role(memberships):
    """Return the actor's highest AI-eligible role, or empty string."""
    held = _roles(memberships).intersection(AI_ASSIST_ROLES)
    for role in ROLE_ORDER:
        if role in held:
            return role
    return ""


def allowed_actions_for_roles(memberships):
    """Return the action_type list permitted for the actor's memberships."""
    roles = _roles(memberships)
    if not roles.intersection(AI_ASSIST_ROLES):
        return []
    actions = [ACTION_DAILY_BRIEFING, ACTION_DRAFT_PARENT_NOTICE]
    if roles.intersection(ACADEMIC_AI_ROLES):
        actions.append(ACTION_AT_RISK_SUMMARY)
    actions.append(ACTION_CUSTOM_QUERY)
    return actions


def ai_status_payload(memberships):
    """Return non-sensitive Gojo AI configuration and role capability metadata."""
    role = primary_ai_role(memberships)
    if not role:
        raise PermissionDenied("You do not have permission to use Gojo.")
    configured = ai_configured()
    return {
        "assistant_name": "Gojo",
        "configured": configured,
        "provider": ai_provider() or None,
        "model": ai_model() if configured else None,
        "scope_role": role,
        "allowed_actions": allowed_actions_for_roles(memberships),
    }


def _config():
    return SchoolConfig.objects.select_related(
        "academic_year",
        "active_marking_period",
    ).first()


def _visible_students(memberships):
    return students.students_for_actor(memberships).filter(status__in=ROSTER_STATUSES)


def _classroom_label(student):
    classroom = getattr(student, "current_classroom", None)
    return classroom.display_name if classroom else "Unassigned"


def _attendance_summary(student_qs, today):
    student_ids = list(student_qs.values_list("pk", flat=True))
    if not student_ids:
        return {"date": today.isoformat(), "rate_pct": 0.0, "present": 0, "total": 0, "absent": 0}
    records = AttendanceRecord.objects.filter(
        student_id__in=student_ids,
        session__date=today,
        session__locked_at__isnull=False,
    )
    total = records.count()
    present = records.filter(status__in=PRESENT_LIKE).count()
    absent = records.filter(status=AttendanceRecord.Status.ABSENT).count()
    rate = 0.0 if not total else round(100.0 * present / total, 1)
    return {
        "date": today.isoformat(),
        "rate_pct": rate,
        "present": present,
        "total": total,
        "absent": absent,
    }


def _at_risk_summary(student_qs, config):
    pass_threshold = float(config.pass_threshold) if config else 70.0
    year_id = config.academic_year_id if config else None

    flagged = {}
    grade_rows = TermSummary.objects.filter(student__in=student_qs).select_related(
        "student__current_classroom",
        "classroom",
    )
    if year_id:
        grade_rows = grade_rows.filter(classroom__academic_year_id=year_id)

    for row in grade_rows:
        avg = row.yearly_avg if row.yearly_avg is not None else row.sem1_avg
        is_fail = row.standing == TermSummary.Standing.FAIL or (
            avg is not None and float(avg) < pass_threshold
        )
        if not is_fail:
            continue
        flagged[row.student_id] = {
            "student_code": row.student.student_code,
            "classroom": row.classroom.display_name if row.classroom else _classroom_label(row.student),
            "avg_pct": float(avg) if avg is not None else None,
            "reasons": ["below_pass_mark"],
        }

    for student in student_qs.filter(status=Student.Status.AT_RISK).select_related("current_classroom"):
        entry = flagged.setdefault(
            student.pk,
            {
                "student_code": student.student_code,
                "classroom": _classroom_label(student),
                "avg_pct": None,
                "reasons": [],
            },
        )
        if "at_risk_status" not in entry["reasons"]:
            entry["reasons"].append("at_risk_status")

    absence_rows = (
        AttendanceRecord.objects.filter(
            student__in=student_qs,
            status=AttendanceRecord.Status.ABSENT,
            session__locked_at__isnull=False,
        )
        .values(
            "student_id",
            "student__student_code",
            "student__current_classroom__grade_level__name",
            "student__current_classroom__section_name",
        )
        .annotate(absent_days=Count("id"))
        .filter(absent_days__gte=HIGH_ABSENCE_DAYS)
        .order_by("-absent_days")[:25]
    )
    for row in absence_rows:
        sid = row["student_id"]
        grade_name = row["student__current_classroom__grade_level__name"] or ""
        section_name = row["student__current_classroom__section_name"] or ""
        classroom_label = f"{grade_name}{section_name}".strip() or "Unassigned"
        entry = flagged.setdefault(
            sid,
            {
                "student_code": row["student__student_code"],
                "classroom": classroom_label,
                "avg_pct": None,
                "reasons": [],
            },
        )
        entry["absent_days"] = row["absent_days"]
        if "high_absenteeism" not in entry["reasons"]:
            entry["reasons"].append("high_absenteeism")

    items = list(flagged.values())[:20]
    return {
        "pass_threshold_pct": pass_threshold,
        "high_absence_threshold_days": HIGH_ABSENCE_DAYS,
        "flagged_count": len(flagged),
        "sample_students": items,
    }


def _waec_summary(student_qs, config, *, include_academic_docs):
    query = WaecCandidate.objects.filter(student__in=student_qs)
    if config and config.academic_year_id:
        query = query.filter(academic_year_id=config.academic_year_id)
    total = query.count()
    unpaid = query.filter(
        exam_fee_status__in={WaecCandidate.FeeStatus.UNPAID, WaecCandidate.FeeStatus.PARTIAL}
    ).count()
    payload = {
        "total_candidates": total,
        "unpaid_fee_count": unpaid,
    }
    if include_academic_docs:
        payload["ready_count"] = query.filter(readiness_status=WaecCandidate.Readiness.READY).count()
        payload["missing_docs_count"] = query.filter(documents_complete=False).count()
    return payload


def _finance_summary(student_qs, config):
    invoices = StudentInvoice.objects.filter(
        student__in=student_qs,
        status__in={
            StudentInvoice.Status.OPEN,
            StudentInvoice.Status.PARTIAL,
            StudentInvoice.Status.PAID,
        },
    )
    outstanding = invoices.aggregate(v=Coalesce(Sum("balance_lrd"), Decimal("0")))["v"] or Decimal("0")
    overdue_count = invoices.filter(balance_lrd__gt=0).count()
    holds = 0
    if config and config.active_marking_period_id:
        holds = ExamClearance.objects.filter(
            student__in=student_qs,
            marking_period_id=config.active_marking_period_id,
            status=ExamClearance.Status.HOLD,
        ).count()
    return {
        "currency": "LRD",
        "total_outstanding_lrd": float(outstanding),
        "overdue_invoice_count": overdue_count,
        "exam_hold_count": holds,
    }


def _school_leadership():
    leadership_roles = (
        StaffProfile.Role.PRINCIPAL,
        StaffProfile.Role.VICE_PRINCIPAL_INSTRUCTION,
        StaffProfile.Role.VICE_PRINCIPAL_STUDENT_AFFAIRS,
        StaffProfile.Role.VICE_PRINCIPAL_ADMINISTRATION,
        StaffProfile.Role.REGISTRAR,
        StaffProfile.Role.BUSINESS_MANAGER,
    )
    profiles = (
        StaffProfile.objects.filter(
            role__in=leadership_roles,
            employment_status=StaffProfile.EmploymentStatus.ACTIVE,
        )
        .select_related("campus")
        .order_by("staff_code")
    )
    entries = [
        {
            "role": row.role,
            "full_name": row.full_name,
            "job_title": row.job_title or row.get_role_display(),
            "campus": row.campus.name if row.campus_id else "All Campuses",
        }
        for row in profiles
    ]
    seen_roles = {row["role"] for row in entries}
    missing_roles = [role for role in leadership_roles if role not in seen_roles]
    if missing_roles:
        memberships = (
            RoleMembership.objects.filter(
                role__in=missing_roles,
                user__app_scope="demo",
                user__is_active=True,
            )
            .select_related("user")
            .order_by("created_at")
        )
        for membership in memberships:
            if membership.role in seen_roles:
                continue
            seen_roles.add(membership.role)
            entries.append(
                {
                    "role": membership.role,
                    "full_name": membership.user.display_name or membership.user.email,
                    "job_title": membership.get_role_display(),
                    "campus": "All Campuses",
                }
            )
    return entries


def _library_summary():
    books = LibraryBook.objects.aggregate(
        titles=Count("id"),
        total_copies=Coalesce(Sum("total_copies"), 0),
        available_copies=Coalesce(Sum("available_copies"), 0),
    )
    active_loans = LibraryLoan.objects.filter(
        status__in={LibraryLoan.Status.ISSUED, LibraryLoan.Status.OVERDUE}
    ).count()
    overdue_loans = LibraryLoan.objects.filter(status=LibraryLoan.Status.OVERDUE).count()
    return {
        "book_titles": books["titles"],
        "total_copies": books["total_copies"],
        "available_copies": books["available_copies"],
        "active_loans": active_loans,
        "overdue_loans": overdue_loans,
        "pdf_materials": LibraryMaterial.objects.count(),
    }


def _transport_summary(config=None):
    year_id = config.academic_year_id if config and config.academic_year_id else None
    rider_filter = Q(assignments__academic_year_id=year_id) if year_id else Q()
    routes = list(
        BusRoute.objects.filter(is_active=True)
        .select_related("campus")
        .annotate(assigned_riders=Count("assignments", filter=rider_filter))
    )
    total_riders = (
        StudentBusAssignment.objects.filter(academic_year_id=year_id).count()
        if year_id
        else StudentBusAssignment.objects.count()
    )
    return {
        "active_routes": len(routes),
        "total_seat_capacity": sum(route.seat_capacity for route in routes),
        "assigned_riders": total_riders,
        "routes": [
            {
                "code": route.code,
                "name": route.name,
                "campus": route.campus.name,
                "capacity": route.seat_capacity,
                "assigned_riders": route.assigned_riders,
            }
            for route in routes[:10]
        ],
    }


def _communications_summary(roles):
    published = Announcement.objects.filter(status=Announcement.Status.PUBLISHED)
    scheduled = Announcement.objects.filter(status=Announcement.Status.SCHEDULED).count()
    open_inquiries = ParentInquiry.objects.exclude(
        status=ParentInquiry.Status.RESOLVED
    ).count()
    payload = {
        "published_announcements": published.count(),
        "scheduled_announcements": scheduled,
        "recent_announcement_titles": list(
            published.order_by("-published_at", "-created_at").values_list("title", flat=True)[:5]
        ),
        "open_parent_inquiries": open_inquiries,
    }
    if roles.intersection(FINANCE_AI_ROLES | {REGISTRAR}):
        wallet = SmsWallet.objects.first()
        payload["sms_wallet_balance_lrd"] = float(wallet.balance_lrd) if wallet else 0.0
    return payload


def _admissions_summary():
    counts = dict(
        AdmissionApplicant.objects.values_list("stage").annotate(total=Count("id"))
    )
    open_count = AdmissionApplicant.objects.exclude(
        stage__in={
            AdmissionApplicant.Stage.ENROLLED,
            AdmissionApplicant.Stage.DECLINED,
        }
    ).count()
    return {
        "open_count": open_count,
        "by_stage": counts,
    }


def build_role_scoped_context(memberships, *, actor=None, pane=None):
    """Build a compact, PII-minimized operational summary strictly scoped to the actor's role."""
    role = primary_ai_role(memberships)
    if not role:
        raise PermissionDenied("You do not have permission to use Gojo.")

    roles = _roles(memberships)
    config = _config()
    today = timezone.localdate()
    student_qs = _visible_students(memberships)
    is_teacher_only = role == TEACHER

    context = {
        "assistant_name": "Gojo",
        "scope_role": role,
        "scope_level": "assigned_classrooms_only" if is_teacher_only else "school_wide",
        "school_name": config.school_name if config else "Gojo Institute",
        "campuses": [
            {"code": row.code, "name": row.name}
            for row in Campus.objects.order_by("name")
        ],
        "divisions": list(Division.objects.order_by("sort_order", "name").values_list("name", flat=True)),
        "school_leadership": _school_leadership(),
        "academic_year": config.academic_year.label if config and config.academic_year else None,
        "active_marking_period": (
            config.active_marking_period.code
            if config and config.active_marking_period
            else None
        ),
        "date": today.isoformat(),
        "visible_student_count": student_qs.count(),
    }

    if actor is not None:
        context["current_user"] = {
            "display_name": getattr(actor, "display_name", "") or getattr(actor, "email", ""),
            "role": role,
        }
    if pane:
        context["active_pane"] = pane

    if is_teacher_only:
        assigned = [
            row.display_name
            for row in timetable.classrooms_for_actor(memberships)
            .select_related("grade_level", "department")[:15]
        ]
        context["assigned_classrooms"] = assigned
    else:
        active_staff = StaffProfile.objects.filter(
            employment_status=StaffProfile.EmploymentStatus.ACTIVE
        )
        context["staff_summary"] = {
            "active_staff": active_staff.count(),
            "active_teachers": active_staff.filter(role=StaffProfile.Role.TEACHER).count(),
        }
        context["library_summary"] = _library_summary()
        context["transport_summary"] = _transport_summary(config)
        context["communications_summary"] = _communications_summary(roles)

    if roles.intersection(ACADEMIC_AI_ROLES):
        context["attendance_today"] = _attendance_summary(student_qs, today)
        uncovered, uncovered_count = timetable.uncovered_slots(memberships)
        context["uncovered_bell_slots"] = {
            "count": uncovered_count,
            "slots": [
                {
                    "classroom": slot.get("classroom_name"),
                    "subject": slot.get("subject_name"),
                    "period": slot.get("period_number"),
                }
                for slot in uncovered[:8]
            ],
        }
        context["at_risk_summary"] = _at_risk_summary(student_qs, config)

    context["waec_readiness"] = _waec_summary(
        student_qs,
        config,
        include_academic_docs=bool(roles.intersection(ACADEMIC_AI_ROLES)),
    )

    if not is_teacher_only and roles.intersection(FINANCE_AI_ROLES):
        context["finance_summary"] = _finance_summary(student_qs, config)

    if not is_teacher_only and roles.intersection(ADMISSIONS_AI_ROLES):
        admissions = _admissions_summary()
        context["open_admissions_count"] = admissions["open_count"]
        context["admissions_summary"] = admissions

    return context


def _validate_request(data, memberships):
    if not isinstance(data, dict):
        raise ValidationError({"non_field_errors": ["Request body must be a JSON object."]})

    action_type = str(data.get("action_type") or "").strip()
    if action_type not in ALL_ACTIONS:
        raise ValidationError(
            {"action_type": [f"Choose one of: {', '.join(ALL_ACTIONS)}."]}
        )

    allowed = allowed_actions_for_roles(memberships)
    if action_type not in allowed:
        raise PermissionDenied("Your role cannot run this AI Assist action.")

    raw_prompt = data.get("prompt")
    prompt = "" if raw_prompt is None else str(raw_prompt).strip()
    if len(prompt) > MAX_PROMPT_CHARS:
        raise ValidationError(
            {"prompt": [f"Prompt must be {MAX_PROMPT_CHARS} characters or fewer."]}
        )
    if action_type == ACTION_CUSTOM_QUERY and not prompt:
        raise ValidationError({"prompt": ["Enter a question for Gojo."]})

    sms_mode = bool(data.get("sms_mode", False))
    pane = str(data.get("pane") or "").strip()[:32] or None

    raw_history = data.get("history") or []
    if not isinstance(raw_history, list):
        raise ValidationError({"history": ["History must be a list of messages."]})
    if len(raw_history) > MAX_HISTORY_MESSAGES:
        raise ValidationError(
            {"history": ["Follow-up limit reached (maximum 3 follow-up turns)."]}
        )

    history = []
    for item in raw_history:
        if not isinstance(item, dict):
            raise ValidationError({"history": ["Each history entry must be an object."]})
        msg_role = str(item.get("role") or "").strip().lower()
        if msg_role not in {"user", "assistant"}:
            raise ValidationError({"history": ["History role must be 'user' or 'assistant'."]})
        content = str(item.get("content") or "").strip()
        if not content:
            continue
        if len(content) > MAX_HISTORY_CONTENT_CHARS:
            raise ValidationError(
                {"history": [f"History message exceeds {MAX_HISTORY_CONTENT_CHARS} characters."]}
            )
        history.append({"role": msg_role, "content": content})

    return action_type, prompt, sms_mode, history, pane


def _system_prompt(context, action_type, sms_mode):
    base = (
        "You are Gojo, the operational AI assistant for Gojo Institute (a Liberian K-12 school). "
        "Answer strictly from the provided JSON operational summary. "
        "Never invent student names, phone numbers, LRD amounts, or facts not present in the context. "
        "Use student codes (e.g. GJS-...) when referring to flagged students. "
        "When asked about school leadership (such as the Principal, Vice Principals, Registrar, or Business Manager), "
        "answer directly from school_leadership in the JSON context. "
        "Keep responses clear, practical, and free of raw markdown asterisks.\n"
        f"Operational Context (JSON):\n{json.dumps(context, separators=(',', ':'))}"
    )
    if action_type == ACTION_DRAFT_PARENT_NOTICE and sms_mode:
        base += (
            "\nSMS Mode: Draft a polite, concise Liberian school parent SMS notice. "
            "Aim for 160 characters or fewer (1 SMS segment), or at most 306 characters (2 segments), "
            "and output only the ready-to-send notice text."
        )
    elif action_type == ACTION_DRAFT_PARENT_NOTICE:
        base += (
            "\nNotice Mode: Draft a polite, concise Liberian school notice to parents/guardians "
            "ready to copy into Announcements or WhatsApp."
        )
    return base


def _initial_user_instruction(action_type, prompt, sms_mode):
    if action_type == ACTION_DAILY_BRIEFING:
        extra = f"\nFocus note: {prompt}" if prompt else ""
        return (
            "Provide a concise Daily School Briefing covering today's attendance, "
            "uncovered bell slots, WAEC deadlines, and overdue fee / exam-hold highlights "
            "available in my role scope." + extra
        )
    if action_type == ACTION_AT_RISK_SUMMARY:
        extra = f"\nFocus note: {prompt}" if prompt else ""
        return (
            "Summarize Grade & At-Risk students below the pass mark or with high absenteeism, "
            "grouping by classroom and listing flagged student codes." + extra
        )
    if action_type == ACTION_DRAFT_PARENT_NOTICE:
        topic = prompt or "a general tuition, attendance, and upcoming marking period reminder"
        mode_hint = "as a concise SMS" if sms_mode else "as a school notice"
        return f"Draft a parent notice {mode_hint} about: {topic}"
    return prompt


def _log_ai_audit(
    *,
    actor,
    role,
    action_type,
    provider,
    model,
    tokens_used,
    input_tokens,
    output_tokens,
    latency_ms,
    turn_count,
    status,
    ip_address=None,
):
    write_audit_event(
        actor=actor,
        role=role,
        app_scope="demo",
        module="ai",
        entity_type="ai_assist",
        action=action_type,
        after_json={
            "action_type": action_type,
            "provider": provider or "",
            "model": model or "",
            "tokens_used": tokens_used,
            "input_tokens": input_tokens,
            "output_tokens": output_tokens,
            "latency_ms": latency_ms,
            "scope_role": role,
            "turn_count": turn_count,
            "status": status,
        },
        headline=f"Gojo {action_type} ({status})",
        ip_address=ip_address,
    )


def run_ai_assist(memberships, actor, data, *, ip_address=None):
    """Validate, scope, execute, and audit one Gojo AI request."""
    role = primary_ai_role(memberships)
    if not role:
        raise PermissionDenied("You do not have permission to use Gojo.")

    action_type, prompt, sms_mode, history, pane = _validate_request(data, memberships)
    turn_count = (len(history) // 2) + 1

    if not ai_configured():
        _log_ai_audit(
            actor=actor,
            role=role,
            action_type=action_type,
            provider=ai_provider(),
            model=ai_model(),
            tokens_used=0,
            input_tokens=0,
            output_tokens=0,
            latency_ms=0,
            turn_count=turn_count,
            status="unconfigured",
            ip_address=ip_address,
        )
        raise EnvelopeError(
            503,
            "ai_not_configured",
            "Gojo is not configured. Set AI_PROVIDER, AI_API_KEY, and AI_MODEL.",
        )

    context = build_role_scoped_context(memberships, actor=actor, pane=pane)
    system_prompt = _system_prompt(context, action_type, sms_mode)

    if history:
        user_content = prompt or "Please continue and refine the previous response."
        messages = [*history, {"role": "user", "content": user_content}]
    else:
        messages = [{"role": "user", "content": _initial_user_instruction(action_type, prompt, sms_mode)}]

    try:
        result = generate_completion(
            system_prompt=system_prompt,
            messages=messages,
            max_tokens=320 if (action_type == ACTION_DRAFT_PARENT_NOTICE and sms_mode) else 900,
            temperature=0.3,
        )
    except AiNotConfiguredError as exc:
        _log_ai_audit(
            actor=actor,
            role=role,
            action_type=action_type,
            provider=ai_provider(),
            model=ai_model(),
            tokens_used=0,
            input_tokens=0,
            output_tokens=0,
            latency_ms=0,
            turn_count=turn_count,
            status="unconfigured",
            ip_address=ip_address,
        )
        raise EnvelopeError(503, "ai_not_configured", str(exc)) from exc
    except AiProviderError as exc:
        _log_ai_audit(
            actor=actor,
            role=role,
            action_type=action_type,
            provider=ai_provider(),
            model=ai_model(),
            tokens_used=0,
            input_tokens=0,
            output_tokens=0,
            latency_ms=0,
            turn_count=turn_count,
            status="provider_error",
            ip_address=ip_address,
        )
        raise EnvelopeError(502, "ai_provider_error", str(exc)) from exc

    _log_ai_audit(
        actor=actor,
        role=role,
        action_type=action_type,
        provider=result.provider,
        model=result.model,
        tokens_used=result.total_tokens,
        input_tokens=result.input_tokens,
        output_tokens=result.output_tokens,
        latency_ms=result.latency_ms,
        turn_count=turn_count,
        status="completed",
        ip_address=ip_address,
    )

    return {
        "action_type": action_type,
        "answer": result.text,
        "provider": result.provider,
        "model": result.model,
        "tokens_used": result.total_tokens,
        "input_tokens": result.input_tokens,
        "output_tokens": result.output_tokens,
        "latency_ms": result.latency_ms,
        "scope_role": role,
        "char_count": len(result.text),
        "sms_segments": sms_segment_count(result.text),
    }
