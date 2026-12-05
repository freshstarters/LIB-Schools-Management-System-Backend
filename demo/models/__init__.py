from demo.models.academics import (
    ClassSubjectAssignment,
    Classroom,
    Subject,
    TeacherAbsence,
    TeacherSubstitution,
    TimetableSlot,
)
from demo.models.admissions import AdmissionApplicant
from demo.models.attendance import AbsenceAlert, AttendanceRecord, AttendanceSession
from demo.models.communications import (
    Announcement,
    ParentInquiry,
    ParentInquiryReply,
    SmsWallet,
    SmsWalletTransaction,
)
from demo.models.finance import ExamClearance, FeeSchedule, PaymentReceipt, StudentInvoice
from demo.models.grades import (
    GradeEntry,
    PromotionDecision,
    ReportExportJob,
    SubjectSummary,
    TermSummary,
)
from demo.models.library import LibraryBook, LibraryLoan, LibraryMaterial
from demo.models.people import (
    AuthorizedPickup,
    ConductNote,
    GuardianProfile,
    StaffProfile,
    Student,
    StudentGuardianLink,
    StudentWelfare,
)
from demo.models.school import (
    AcademicYear,
    Campus,
    Department,
    Division,
    GradeLevel,
    MarkingPeriod,
    SchoolConfig,
)
from demo.models.transport import BusRoute, BusStop, StudentBusAssignment
from demo.models.waec import WaecCandidate

__all__ = [
    "AbsenceAlert",
    "AcademicYear",
    "AdmissionApplicant",
    "Announcement",
    "AttendanceRecord",
    "AttendanceSession",
    "AuthorizedPickup",
    "BusRoute",
    "BusStop",
    "Campus",
    "ClassSubjectAssignment",
    "Classroom",
    "ConductNote",
    "Department",
    "Division",
    "ExamClearance",
    "FeeSchedule",
    "GradeEntry",
    "GradeLevel",
    "GuardianProfile",
    "LibraryBook",
    "LibraryLoan",
    "LibraryMaterial",
    "MarkingPeriod",
    "ParentInquiry",
    "ParentInquiryReply",
    "PaymentReceipt",
    "PromotionDecision",
    "ReportExportJob",
    "SchoolConfig",
    "SmsWallet",
    "SmsWalletTransaction",
    "StaffProfile",
    "Student",
    "StudentBusAssignment",
    "StudentGuardianLink",
    "StudentInvoice",
    "StudentWelfare",
    "Subject",
    "SubjectSummary",
    "TeacherAbsence",
    "TeacherSubstitution",
    "TermSummary",
    "TimetableSlot",
    "WaecCandidate",
]
