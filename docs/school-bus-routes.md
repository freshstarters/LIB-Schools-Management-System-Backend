# School Bus Routes

Gojo Institute manages campus shuttle routes, ordered pickup and drop-off stops, driver and conductor contacts, and student bus assignments across its Sinkor and Paynesville campuses.

## Roles & Access

| Action | Principal | Support Staff (Transport Coordinator) | Registrar / Teacher | Parent | Student |
|---|---|---|---|---|---|
| View Routes & Ordered Stops | Yes | Yes (campus-scoped) | Yes | Linked children's campus (no roster) | Own campus (no roster) |
| Create / Edit / Deactivate Routes & Stops | Yes | Yes (campus-scoped) | No | No | No |
| Assign / Move / Remove Students | Yes | Yes (campus-scoped) | No | No | No |
| Override Seat Capacity | Yes | No (`403` without Principal) | No | No | No |

## Routes & Ordered Stops

`GET` and `POST /api/demo/v1/transport/routes/`, and `GET`, `PATCH`, and `DELETE /api/demo/v1/transport/routes/<id>/`, manage `BusRoute` and `BusStop` records:

- Each route is scoped to a campus with a unique `(campus, code)`, `name`, `vehicle_plate`, `seat_capacity` (`>= 1`), `driver_name`, Liberian `+231` `driver_phone`, optional `conductor_name` and `conductor_phone`, and `is_active`.
- Stops are maintained inline as an ordered list (`order`, `stop_name`, `pickup_time`, `dropoff_time`).
- Reordering stops updates sequences atomically. Removing a stop or deleting a route that still has student assignments is blocked; routes with historical rosters can be deactivated (`is_active = false`) instead, which preserves existing records while blocking new assignments.
- Lowering `seat_capacity` below current riders is permitted and flags the route as over capacity.

## Student Assignments & Capacity Guardrails

`GET` and `POST /api/demo/v1/transport/assignments/` and `PATCH` and `DELETE /api/demo/v1/transport/assignments/<id>/` manage `StudentBusAssignment` records scoped by `(student, academic_year)`:

- **Same-campus & active checks:** Only enrolled students (`active`, `honor_roll`, `at_risk`) on the route's campus can be assigned to active routes. Past academic years are read-only.
- **Explicit reassignment:** Attempting to `POST` a student who already has an assignment for that academic year returns `409 student_already_assigned` with their current route and stop; staff can explicitly move the student via `PATCH`.
- **Seat capacity enforcement:** Assigning or moving a student onto a route at or above `seat_capacity` returns `409 route_capacity_exceeded` unless `confirm_over_capacity: true` is passed by a `Principal` (recorded in `over_capacity_approved_by` and `AuditEvent`). Updating a student's stop on their current route does not trigger a capacity block.
- **Automatic seat release:** Withdrawing a student or transferring a student to another campus automatically releases their current-year bus assignment and logs an `AuditEvent`, while keeping prior-year assignments intact for history.

## Student Inspector & Portals

- **Student Inspector (`Welfare & Pickup` subtab):** Displays the student's current assigned route code and name, vehicle plate, stop, pickup/drop-off times, driver/conductor contacts, and deep-link to `/transport`. Principal and Support Staff can assign, change route/stop, or remove the assignment directly from the drawer.
- **Parent & Student Portals:** The `School Bus Routes` screen highlights the student's or linked children's assigned route and stop schedule alongside active campus routes without exposing other students' names or roster counts.

## Local Seed

`python manage.py seed_gojo_demo` (when `DEBUG=True` and `SEED_GOJO_PASSWORD` is set) idempotently seeds an active `BusRoute` with ordered `BusStop` rows and `StudentBusAssignment` riders for every campus (`Sinkor–Tubman Blvd Express`, `Paynesville–Red Light Shuttle`, `Gardnersville–Freeway Shuttle`, and a fallback for any additional campus).
