from django.db.models import Q


def match_patient(word):
    """Patients whose name, number or phone contains one word."""

    return (
        Q(first_name__icontains=word)
        | Q(middle_name__icontains=word)
        | Q(last_name__icontains=word)
        | Q(patient_number__icontains=word)
        | Q(phone_number__icontains=word)
    )


def search_patients(patients, query):
    """Every word must match, so "Jane Doe" finds Jane Doe."""

    for word in query.split():
        patients = patients.filter(match_patient(word))

    return patients
