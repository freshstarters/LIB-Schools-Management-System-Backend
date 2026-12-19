from django.urls import path

from core.service.auth import DOOR_DEMO
from demo.views.classes import (
    AbsenceView,
    ClassroomDetailView,
    ClassroomListView,
    ClassroomSubjectsView,
    SubjectListView,
    SubstitutionListView,
    TeacherOptionListView,
    TimetableDetailView,
    TimetableListView,
    UncoveredTimetableView,
)
from demo.views.ai import AiAssistView
from demo.views.admissions import (
    AdmissionDetailView,
    AdmissionEnrollView,
    AdmissionListView,
    AdmissionStageView,
)
from demo.views.audit import AuditLogListView
from demo.views.attendance import (
    AttendanceAlertsDispatchView,
    AttendanceBulkView,
    AttendanceSummaryView,
    AttendanceUnlockView,
)
from demo.views.communications import (
    AnnouncementArchiveView,
    AnnouncementDetailView,
    AnnouncementListView,
    AnnouncementPublishView,
    NotificationLogListView,
    ParentInquiryDetailView,
    ParentInquiryListView,
    ParentInquiryReplyView,
    SmsWalletTopUpView,
    SmsWalletView,
)
from demo.views.dashboard import DashboardView, SearchView
from demo.views.departments import DepartmentDetailView, DepartmentListView
from demo.views.finance import (
    ClearanceOverrideView,
    FeeScheduleDetailView,
    FeeScheduleListView,
    InvoiceBatchGenerateView,
    InvoiceDetailView,
    InvoiceListView,
    PaymentListView,
    PaymentVoidView,
    ReceiptPdfView,
)
from demo.views.grades import (
    GradeMatrixView,
    GradePeriodLockView,
    GradePeriodUnlockView,
    GradeSemesterLockView,
    GradeSemesterUnlockView,
    GradeSheetView,
)
from demo.views.library import (
    LibraryBookDetailView,
    LibraryBookListView,
    LibraryLoanListView,
    LibraryLoanReturnView,
    LibraryMaterialDetailView,
    LibraryMaterialFileView,
    LibraryMaterialListView,
)
from demo.views.promotions import (
    AcademicYearCloneStructureView,
    PromotionDecisionCsvView,
    PromotionDecisionListView,
    PromotionExecuteView,
    PromotionPreviewView,
)
from demo.views.reports import (
    BulkClassReportCardsView,
    ClassGradeSheetCsvView,
    ClassGradeSheetPdfView,
    ReportExportJobDetailView,
    ReportExportJobListView,
    StudentReportCardPdfView,
    StudentTranscriptPdfView,
)
from demo.views.settings import (
    AcademicYearDetailView,
    AcademicYearListView,
    CampusDetailView,
    CampusListView,
    DemoConfigView,
    GradeLevelListView,
    IntegrationStatusView,
    SettingsView,
)
from demo.views.parents import (
    ParentAccountView,
    ParentChildDetailView,
    ParentChildrenView,
    ParentDeactivateView,
    ParentDetailView,
    ParentInviteView,
    ParentListView,
    ParentReactivateView,
    ParentResetPasswordView,
)
from demo.views.parent_portal import (
    ParentPortalChildAttendanceView,
    ParentPortalChildFeesView,
    ParentPortalChildGradesView,
    ParentPortalChildLibraryView,
    ParentPortalChildOverviewView,
    ParentPortalChildrenView,
    ParentPortalChildTimetableView,
    ParentPortalChildTransportView,
    ParentPortalInquiryDetailView,
    ParentPortalInquiryListView,
    ParentPortalInquiryReplyView,
    ParentPortalPreferencesView,
)
from demo.views.student_portal import StudentPortalMeView
from demo.views.students import (
    StudentAccountView,
    StudentConductView,
    StudentDetailView,
    StudentInviteView,
    StudentListView,
    StudentPickupDetailView,
    StudentPickupListView,
    StudentResetPasswordView,
    StudentWelfareView,
    StudentWithdrawView,
)
from demo.views.teachers import (
    TeacherAccountView,
    TeacherDeactivateView,
    TeacherDetailView,
    TeacherInviteView,
    TeacherListView,
    TeacherReactivateView,
    TeacherResetPasswordView,
)
from demo.views.transport import (
    BusRouteDetailView,
    BusRouteListView,
    StudentBusAssignmentDetailView,
    StudentBusAssignmentListView,
)
from demo.views.waec import (
    WaecCandidateDetailView,
    WaecCandidateListView,
    WaecCandidateSyncView,
)
from core.views.auth import (
    AccountPasswordResetView,
    GoogleView,
    LoginView,
    LogoutView,
    MeView,
    PasswordChangeView,
    RefreshView,
    SessionDetailView,
    SessionsView,
)
from core.views.onboarding import (
    InviteAcceptView,
    InviteCreateView,
    InviteRevokeView,
    PasswordResetConfirmView,
    PasswordResetRequestView,
)

urlpatterns = [
    path("dashboard/", DashboardView.as_view(), name="demo-dashboard"),
    path("audit-logs/", AuditLogListView.as_view(), name="demo-audit-logs"),
    path("ai/assist/", AiAssistView.as_view(), name="demo-ai-assist"),
    path("search/", SearchView.as_view(), name="demo-search"),
    path("settings/", SettingsView.as_view(), name="demo-settings"),
    path("campuses/", CampusListView.as_view(), name="demo-campuses"),
    path("campuses/<uuid:campus_id>/", CampusDetailView.as_view(), name="demo-campus-detail"),
    path("academic-years/", AcademicYearListView.as_view(), name="demo-academic-years"),
    path(
        "academic-years/<uuid:year_id>/",
        AcademicYearDetailView.as_view(),
        name="demo-academic-year-detail",
    ),
    path(
        "academic-years/<uuid:year_id>/clone-structure/",
        AcademicYearCloneStructureView.as_view(),
        name="demo-academic-year-clone-structure",
    ),
    path("promotions/preview/", PromotionPreviewView.as_view(), name="demo-promotions-preview"),
    path("promotions/execute/", PromotionExecuteView.as_view(), name="demo-promotions-execute"),
    path("promotions/decisions/", PromotionDecisionListView.as_view(), name="demo-promotions-decisions"),
    path(
        "promotions/decisions/export.csv",
        PromotionDecisionCsvView.as_view(),
        name="demo-promotions-decisions-csv",
    ),
    path("grade-levels/", GradeLevelListView.as_view(), name="demo-grade-levels"),
    path("departments/", DepartmentListView.as_view(), name="demo-departments"),
    path(
        "departments/<uuid:department_id>/",
        DepartmentDetailView.as_view(),
        name="demo-department-detail",
    ),
    path("integrations/status/", IntegrationStatusView.as_view(), name="demo-integration-status"),
    path("subjects/", SubjectListView.as_view(), name="demo-subjects"),
    path("classes/", ClassroomListView.as_view(), name="demo-classes"),
    path("classes/teachers/", TeacherOptionListView.as_view(), name="demo-class-teachers"),
    path("classes/<uuid:classroom_id>/", ClassroomDetailView.as_view(), name="demo-class-detail"),
    path(
        "classes/<uuid:classroom_id>/subjects/",
        ClassroomSubjectsView.as_view(),
        name="demo-class-subjects",
    ),
    path("timetable/", TimetableListView.as_view(), name="demo-timetable"),
    path("timetable/uncovered/", UncoveredTimetableView.as_view(), name="demo-timetable-uncovered"),
    path("timetable/absences/", AbsenceView.as_view(), name="demo-timetable-absences"),
    path(
        "timetable/substitutions/",
        SubstitutionListView.as_view(),
        name="demo-timetable-substitutions",
    ),
    path("timetable/<uuid:slot_id>/", TimetableDetailView.as_view(), name="demo-timetable-detail"),
    path("attendance/bulk/", AttendanceBulkView.as_view(), name="demo-attendance-bulk"),
    path("attendance/summary/", AttendanceSummaryView.as_view(), name="demo-attendance-summary"),
    path(
        "attendance/sessions/<uuid:session_id>/unlock/",
        AttendanceUnlockView.as_view(),
        name="demo-attendance-unlock",
    ),
    path(
        "attendance/alerts/dispatch/",
        AttendanceAlertsDispatchView.as_view(),
        name="demo-attendance-alerts-dispatch",
    ),
    path("grades/sheet/", GradeSheetView.as_view(), name="demo-grades-sheet"),
    path("grades/matrix/", GradeMatrixView.as_view(), name="demo-grades-matrix"),
    path(
        "grades/periods/<uuid:period_id>/lock/",
        GradePeriodLockView.as_view(),
        name="demo-grades-period-lock",
    ),
    path(
        "grades/periods/<uuid:period_id>/unlock/",
        GradePeriodUnlockView.as_view(),
        name="demo-grades-period-unlock",
    ),
    path("waec/candidates/", WaecCandidateListView.as_view(), name="demo-waec-candidates"),
    path("library/books/", LibraryBookListView.as_view(), name="demo-library-books"),
    path(
        "library/books/<uuid:book_id>/",
        LibraryBookDetailView.as_view(),
        name="demo-library-book-detail",
    ),
    path("library/loans/", LibraryLoanListView.as_view(), name="demo-library-loans"),
    path(
        "library/loans/<uuid:loan_id>/return/",
        LibraryLoanReturnView.as_view(),
        name="demo-library-loan-return",
    ),
    path("library/materials/", LibraryMaterialListView.as_view(), name="demo-library-materials"),
    path(
        "library/materials/<uuid:material_id>/",
        LibraryMaterialDetailView.as_view(),
        name="demo-library-material-detail",
    ),
    path(
        "library/materials/<uuid:material_id>/file/",
        LibraryMaterialFileView.as_view(),
        name="demo-library-material-file",
    ),
    path("transport/routes/", BusRouteListView.as_view(), name="demo-transport-routes"),
    path(
        "transport/routes/<uuid:route_id>/",
        BusRouteDetailView.as_view(),
        name="demo-transport-route-detail",
    ),
    path(
        "transport/assignments/",
        StudentBusAssignmentListView.as_view(),
        name="demo-transport-assignments",
    ),
    path(
        "transport/assignments/<uuid:assignment_id>/",
        StudentBusAssignmentDetailView.as_view(),
        name="demo-transport-assignment-detail",
    ),
    path("waec/candidates/sync/", WaecCandidateSyncView.as_view(), name="demo-waec-candidates-sync"),
    path(
        "waec/candidates/<uuid:candidate_id>/",
        WaecCandidateDetailView.as_view(),
        name="demo-waec-candidate-detail",
    ),
    path("fees/schedules/", FeeScheduleListView.as_view(), name="demo-fees-schedules"),
    path(
        "fees/schedules/<uuid:schedule_id>/",
        FeeScheduleDetailView.as_view(),
        name="demo-fees-schedule-detail",
    ),
    path("fees/invoices/", InvoiceListView.as_view(), name="demo-fees-invoices"),
    path(
        "fees/invoices/generate-batch/",
        InvoiceBatchGenerateView.as_view(),
        name="demo-fees-invoices-generate-batch",
    ),
    path(
        "fees/invoices/<uuid:invoice_id>/",
        InvoiceDetailView.as_view(),
        name="demo-fees-invoice-detail",
    ),
    path("fees/payments/", PaymentListView.as_view(), name="demo-fees-payments"),
    path(
        "fees/payments/<uuid:receipt_id>/void/",
        PaymentVoidView.as_view(),
        name="demo-fees-payment-void",
    ),
    path(
        "fees/receipts/<uuid:receipt_id>.pdf",
        ReceiptPdfView.as_view(),
        name="demo-fees-receipt-pdf",
    ),
    path(
        "fees/clearance/override/",
        ClearanceOverrideView.as_view(),
        name="demo-fees-clearance-override",
    ),
    path(
        "grades/semesters/<int:semester>/lock/",
        GradeSemesterLockView.as_view(),
        name="demo-grades-semester-lock",
    ),
    path(
        "grades/semesters/<int:semester>/unlock/",
        GradeSemesterUnlockView.as_view(),
        name="demo-grades-semester-unlock",
    ),
    path(
        "reports/student/<uuid:student_id>/report-card.pdf",
        StudentReportCardPdfView.as_view(),
        name="demo-report-card-pdf",
    ),
    path(
        "reports/student/<uuid:student_id>/transcript.pdf",
        StudentTranscriptPdfView.as_view(),
        name="demo-transcript-pdf",
    ),
    path(
        "reports/class/<uuid:classroom_id>/bulk-report-cards/",
        BulkClassReportCardsView.as_view(),
        name="demo-bulk-report-cards",
    ),
    path(
        "reports/jobs/",
        ReportExportJobListView.as_view(),
        name="demo-report-job-list",
    ),
    path(
        "reports/jobs/<uuid:job_id>/",
        ReportExportJobDetailView.as_view(),
        name="demo-report-job-detail",
    ),
    path(
        "reports/class/<uuid:classroom_id>/grade-sheet.csv",
        ClassGradeSheetCsvView.as_view(),
        name="demo-grade-sheet-csv",
    ),
    path(
        "reports/class/<uuid:classroom_id>/grade-sheet.pdf",
        ClassGradeSheetPdfView.as_view(),
        name="demo-grade-sheet-pdf",
    ),
    path("students/", StudentListView.as_view(), name="demo-students"),
    path("admissions/", AdmissionListView.as_view(), name="demo-admissions"),
    path(
        "admissions/<uuid:applicant_id>/",
        AdmissionDetailView.as_view(),
        name="demo-admission-detail",
    ),
    path(
        "admissions/<uuid:applicant_id>/stage/",
        AdmissionStageView.as_view(),
        name="demo-admission-stage",
    ),
    path(
        "admissions/<uuid:applicant_id>/enroll/",
        AdmissionEnrollView.as_view(),
        name="demo-admission-enroll",
    ),
    path("students/<uuid:student_id>/", StudentDetailView.as_view(), name="demo-student-detail"),
    path(
        "students/<uuid:student_id>/withdraw/",
        StudentWithdrawView.as_view(),
        name="demo-student-withdraw",
    ),
    path(
        "students/<uuid:student_id>/welfare/",
        StudentWelfareView.as_view(),
        name="demo-student-welfare",
    ),
    path(
        "students/<uuid:student_id>/pickups/",
        StudentPickupListView.as_view(),
        name="demo-student-pickups",
    ),
    path(
        "students/<uuid:student_id>/pickups/<uuid:pickup_id>/",
        StudentPickupDetailView.as_view(),
        name="demo-student-pickup-detail",
    ),
    path(
        "students/<uuid:student_id>/conduct/",
        StudentConductView.as_view(),
        name="demo-student-conduct",
    ),
    path(
        "students/<uuid:student_id>/account/",
        StudentAccountView.as_view(),
        name="demo-student-account",
    ),
    path(
        "students/<uuid:student_id>/send-invite/",
        StudentInviteView.as_view(),
        name="demo-student-invite",
    ),
    path(
        "students/<uuid:student_id>/reset-password/",
        StudentResetPasswordView.as_view(),
        name="demo-student-reset-password",
    ),
    path("teachers/", TeacherListView.as_view(), name="demo-teachers"),
    path("teachers/<uuid:staff_id>/", TeacherDetailView.as_view(), name="demo-teacher-detail"),
    path(
        "teachers/<uuid:staff_id>/send-invite/",
        TeacherInviteView.as_view(),
        name="demo-teacher-invite",
    ),
    path(
        "teachers/<uuid:staff_id>/account/",
        TeacherAccountView.as_view(),
        name="demo-teacher-account",
    ),
    path(
        "teachers/<uuid:staff_id>/reset-password/",
        TeacherResetPasswordView.as_view(),
        name="demo-teacher-reset-password",
    ),
    path(
        "teachers/<uuid:staff_id>/deactivate/",
        TeacherDeactivateView.as_view(),
        name="demo-teacher-deactivate",
    ),
    path(
        "teachers/<uuid:staff_id>/reactivate/",
        TeacherReactivateView.as_view(),
        name="demo-teacher-reactivate",
    ),
    path("parents/", ParentListView.as_view(), name="demo-parents"),
    path("parents/<uuid:parent_id>/", ParentDetailView.as_view(), name="demo-parent-detail"),
    path(
        "parents/<uuid:parent_id>/send-invite/",
        ParentInviteView.as_view(),
        name="demo-parent-invite",
    ),
    path(
        "parents/<uuid:parent_id>/account/",
        ParentAccountView.as_view(),
        name="demo-parent-account",
    ),
    path(
        "parents/<uuid:parent_id>/reset-password/",
        ParentResetPasswordView.as_view(),
        name="demo-parent-reset-password",
    ),
    path(
        "parents/<uuid:parent_id>/deactivate/",
        ParentDeactivateView.as_view(),
        name="demo-parent-deactivate",
    ),
    path(
        "parents/<uuid:parent_id>/reactivate/",
        ParentReactivateView.as_view(),
        name="demo-parent-reactivate",
    ),
    path(
        "parents/<uuid:parent_id>/children/",
        ParentChildrenView.as_view(),
        name="demo-parent-children",
    ),
    path(
        "parents/<uuid:parent_id>/children/<uuid:link_id>/",
        ParentChildDetailView.as_view(),
        name="demo-parent-child-detail",
    ),
    path("announcements/", AnnouncementListView.as_view(), name="demo-announcement-list"),
    path(
        "announcements/<uuid:announcement_id>/",
        AnnouncementDetailView.as_view(),
        name="demo-announcement-detail",
    ),
    path(
        "announcements/<uuid:announcement_id>/publish/",
        AnnouncementPublishView.as_view(),
        name="demo-announcement-publish",
    ),
    path(
        "announcements/<uuid:announcement_id>/archive/",
        AnnouncementArchiveView.as_view(),
        name="demo-announcement-archive",
    ),
    path("sms-wallet/", SmsWalletView.as_view(), name="demo-sms-wallet"),
    path("sms-wallet/topup/", SmsWalletTopUpView.as_view(), name="demo-sms-wallet-topup"),
    path("notifications/logs/", NotificationLogListView.as_view(), name="demo-notification-logs"),
    path("inquiries/", ParentInquiryListView.as_view(), name="demo-inquiry-list"),
    path(
        "inquiries/<uuid:inquiry_id>/",
        ParentInquiryDetailView.as_view(),
        name="demo-inquiry-detail",
    ),
    path(
        "inquiries/<uuid:inquiry_id>/replies/",
        ParentInquiryReplyView.as_view(),
        name="demo-inquiry-replies",
    ),
    path(
        "portal/parent/children/",
        ParentPortalChildrenView.as_view(),
        name="demo-portal-parent-children",
    ),
    path(
        "portal/parent/children/<uuid:student_id>/overview/",
        ParentPortalChildOverviewView.as_view(),
        name="demo-portal-parent-child-overview",
    ),
    path(
        "portal/parent/children/<uuid:student_id>/attendance/",
        ParentPortalChildAttendanceView.as_view(),
        name="demo-portal-parent-child-attendance",
    ),
    path(
        "portal/parent/children/<uuid:student_id>/grades/",
        ParentPortalChildGradesView.as_view(),
        name="demo-portal-parent-child-grades",
    ),
    path(
        "portal/parent/children/<uuid:student_id>/fees/",
        ParentPortalChildFeesView.as_view(),
        name="demo-portal-parent-child-fees",
    ),
    path(
        "portal/parent/children/<uuid:student_id>/timetable/",
        ParentPortalChildTimetableView.as_view(),
        name="demo-portal-parent-child-timetable",
    ),
    path(
        "portal/parent/children/<uuid:student_id>/transport/",
        ParentPortalChildTransportView.as_view(),
        name="demo-portal-parent-child-transport",
    ),
    path(
        "portal/parent/children/<uuid:student_id>/library/",
        ParentPortalChildLibraryView.as_view(),
        name="demo-portal-parent-child-library",
    ),
    path(
        "portal/parent/preferences/",
        ParentPortalPreferencesView.as_view(),
        name="demo-portal-parent-preferences",
    ),
    path(
        "portal/parent/inquiries/",
        ParentPortalInquiryListView.as_view(),
        name="demo-portal-parent-inquiries",
    ),
    path(
        "portal/parent/inquiries/<uuid:inquiry_id>/",
        ParentPortalInquiryDetailView.as_view(),
        name="demo-portal-parent-inquiry-detail",
    ),
    path(
        "portal/parent/inquiries/<uuid:inquiry_id>/replies/",
        ParentPortalInquiryReplyView.as_view(),
        name="demo-portal-parent-inquiry-replies",
    ),
    path(
        "portal/student/me/",
        StudentPortalMeView.as_view(),
        name="demo-portal-student-me",
    ),
    path("auth/config/", DemoConfigView.as_view(), name="demo-auth-config"),
    path("auth/sessions/", SessionsView.as_view(door=DOOR_DEMO), name="demo-auth-sessions"),
    path(
        "auth/sessions/<uuid:session_id>/",
        SessionDetailView.as_view(door=DOOR_DEMO),
        name="demo-auth-session-detail",
    ),
    path("auth/login/", LoginView.as_view(door=DOOR_DEMO), name="demo-auth-login"),
    path("auth/google/", GoogleView.as_view(door=DOOR_DEMO), name="demo-auth-google"),
    path("auth/refresh/", RefreshView.as_view(door=DOOR_DEMO), name="demo-auth-refresh"),
    path("auth/logout/", LogoutView.as_view(door=DOOR_DEMO), name="demo-auth-logout"),
    path("auth/me/", MeView.as_view(door=DOOR_DEMO), name="demo-auth-me"),
    path("auth/password/", PasswordChangeView.as_view(door=DOOR_DEMO), name="demo-auth-password"),
    path(
        "auth/accounts/<uuid:user_id>/reset-password/",
        AccountPasswordResetView.as_view(door=DOOR_DEMO),
        name="demo-auth-account-reset-password",
    ),
    path("auth/invites/", InviteCreateView.as_view(door=DOOR_DEMO), name="demo-auth-invites"),
    path(
        "auth/invites/accept/",
        InviteAcceptView.as_view(door=DOOR_DEMO),
        name="demo-auth-invite-accept",
    ),
    path(
        "auth/invites/<uuid:invite_id>/revoke/",
        InviteRevokeView.as_view(door=DOOR_DEMO),
        name="demo-auth-invite-revoke",
    ),
    path(
        "auth/password-reset/request/",
        PasswordResetRequestView.as_view(door=DOOR_DEMO),
        name="demo-auth-password-reset-request",
    ),
    path(
        "auth/password-reset/confirm/",
        PasswordResetConfirmView.as_view(door=DOOR_DEMO),
        name="demo-auth-password-reset-confirm",
    ),
]
