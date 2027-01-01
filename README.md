# Hospital Queue Management System

A Django application that takes outpatients from reception to a completed
visit, with emergency, laboratory, pharmacy, billing and reporting. It is an
academic demonstration project and is **not ready for use in a real
hospital**.

## Patient journey

Reception → Triage queue → Triage assessment and priority → OPD queue →
Consultation → Laboratory and pharmacy if needed → Visit completed → Billing

- Patients are called by clinical priority, then first come, first served.
- Undoing a priority change is last in, first out, for queue managers and
  administrators only.
- Emergency cases never join the ordinary queues.
- The system records clinical decisions. It does not make them.

## Roles

| Role | Main work |
|---|---|
| Receptionist | Register and correct patients, register visits, call patients |
| Triage Nurse | Assess patients and set their priority; emergency cases |
| Doctor | Consultations, test requests, prescriptions; emergency cases |
| Laboratory Staff | Process requests and record results |
| Pharmacist | Dispense prescriptions |
| Cashier | Charges, payments and receipts |
| Queue Manager | Run a department's queue, undo priority changes |
| Auditor | Reports and the audit trail, view only |
| System Administrator | Prices, visit closure, reports, staff accounts |

Nurses, doctors, receptionists and queue managers work in the queue of their
assigned department, so give each of them one.

## Installing

Requires Python 3.13. From the project folder, in PowerShell:

```
python -m venv .venv
.venv\Scripts\Activate.ps1
pip install -r requirements.txt
```

## Demonstration

This uses its own file, `demo.sqlite3`. It needs no PostgreSQL and cannot
reach the hospital database.

```
python manage.py migrate --settings=config.demo_settings
python manage.py seed_demo --settings=config.demo_settings
python manage.py runserver 8001 --settings=config.demo_settings
```

`seed_demo` prints the accounts and their password. Add
`--password <your choice>` to set it yourself. Open http://127.0.0.1:8001/.
To start again, stop the server, delete `demo.sqlite3` and repeat.

Sessions end whenever the demo server restarts, unless `DJANGO_SECRET_KEY`
is set.

## Running on PostgreSQL

Create a database and a role that owns it, without superuser or CREATEDB
rights. Set the environment variables listed in `.env.example`; at least
`DJANGO_SECRET_KEY` and `DB_PASSWORD`. Then:

```
python manage.py migrate
python manage.py createsuperuser
python manage.py runserver
```

A superuser created this way is a System Administrator. Create the other
staff under Administration. The departments need the codes `TRIAGE`, `OPD`,
`LAB` and `PHARM`; patients are routed by code, so codes cannot be changed.

Back up before every migration, and check that the backup restores:

```
pg_dump -Fc -U hospital_app -h 127.0.0.1 -f backup.dump hospital_queue
```

Backups contain patient data. Keep them out of Git and encrypt them.

## Tests

```
python manage.py test --settings=config.test_settings
```

This runs in memory on SQLite and skips the concurrency tests, which need
real row locks. To run everything, use a **separate** PostgreSQL server, or a
role used only for tests that may create databases. Never give `CREATEDB` to
`hospital_app`.

```
$env:TEST_DB_USER = "test_role"
$env:TEST_DB_PASSWORD = "..."
$env:TEST_DB_PORT = "5433"
python manage.py test --settings=config.test_settings
```

## How it is organised

| App | Holds |
|---|---|
| `accounts` | Staff, roles, sign-in, home pages |
| `patients` | Patients, visits, history, visit closure |
| `queues` | Departments, tickets, priority, undo, delays |
| `clinical` | Triage, consultations, shared page layout |
| `emergency` | Emergency cases |
| `laboratory`, `pharmacy`, `billing` | Requests, prescriptions, bills |
| `audit` | Reports, audit trail, protection against repeated forms |

Each `services.py` checks the role and the rules, locks the rows it changes
and writes the history in one transaction. Views only handle the request.

Queue operations lock in this order: departments by number, patient, ticket,
visit. Keep to it when adding new ones, or they may deadlock.

## Known limitations

- **Charges and payments cannot be reversed or corrected.** Records are
  permanent. A reversal feature should add new, opposite entries that name
  who approved them, never edit or delete the old ones.
- There is no stock control. Dispensing is checked against the quantity
  prescribed only.
- Payments are recorded, not processed. There is no M-PESA connection.
- Two people who register the same patient at the same moment, on separate
  forms, are not warned about each other.
- A visit with a completed triage but no consultation and no active ticket
  cannot be closed.
- Laboratory test names are free text.
- History records are protected by the application. Someone with direct
  database access could still change them.

## Before any real use

HTTPS hosting and static file serving, encrypted automatic backups, sign-in
limits shared between servers, database-level protection of history records,
monitoring, load testing, a data protection review and clinical approval.
