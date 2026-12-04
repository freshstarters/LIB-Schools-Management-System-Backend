"""Campus school bus routes, ordered stops, and student route assignments."""

import uuid

from django.conf import settings
from django.db import models


class BusRoute(models.Model):
    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    campus = models.ForeignKey(
        "demo.Campus",
        on_delete=models.PROTECT,
        related_name="bus_routes",
    )
    code = models.CharField(max_length=32)
    name = models.CharField(max_length=160)
    vehicle_plate = models.CharField(max_length=40)
    seat_capacity = models.PositiveSmallIntegerField()
    driver_name = models.CharField(max_length=120)
    driver_phone = models.CharField(max_length=24)
    conductor_name = models.CharField(max_length=120, blank=True, default="")
    conductor_phone = models.CharField(max_length=24, blank=True, default="")
    is_active = models.BooleanField(default=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["campus__name", "code", "name"]
        constraints = [
            models.UniqueConstraint(
                fields=["campus", "code"],
                name="one_bus_route_code_per_campus",
            ),
            models.CheckConstraint(
                condition=models.Q(seat_capacity__gte=1),
                name="bus_route_positive_seat_capacity",
            ),
        ]

    def __str__(self):
        return f"{self.code} {self.name}"


class BusStop(models.Model):
    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    route = models.ForeignKey(
        BusRoute,
        on_delete=models.CASCADE,
        related_name="stops",
    )
    order = models.PositiveSmallIntegerField()
    stop_name = models.CharField(max_length=160)
    pickup_time = models.TimeField(null=True, blank=True)
    dropoff_time = models.TimeField(null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["order", "stop_name"]
        constraints = [
            models.UniqueConstraint(
                fields=["route", "order"],
                name="one_bus_stop_order_per_route",
            ),
            models.CheckConstraint(
                condition=models.Q(order__gte=1),
                name="bus_stop_positive_order",
            ),
        ]

    def __str__(self):
        return f"{self.route_id} #{self.order} {self.stop_name}"


class StudentBusAssignment(models.Model):
    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    student = models.ForeignKey(
        "demo.Student",
        on_delete=models.PROTECT,
        related_name="bus_assignments",
    )
    route = models.ForeignKey(
        BusRoute,
        on_delete=models.PROTECT,
        related_name="assignments",
    )
    stop = models.ForeignKey(
        BusStop,
        on_delete=models.PROTECT,
        related_name="assignments",
    )
    academic_year = models.ForeignKey(
        "demo.AcademicYear",
        on_delete=models.PROTECT,
        related_name="bus_assignments",
    )
    over_capacity_approved_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="approved_over_capacity_bus_assignments",
    )
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["route__code", "stop__order", "student__full_name"]
        constraints = [
            models.UniqueConstraint(
                fields=["student", "academic_year"],
                name="one_bus_assignment_per_student_year",
            )
        ]

    def __str__(self):
        return f"{self.student_id} -> {self.route_id} ({self.academic_year_id})"
