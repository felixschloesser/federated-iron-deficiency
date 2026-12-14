"""What crosses between practice and hospital (the report's R6: DD6, DD1, DD2
and I2): data minimisation read from the gRPC contract itself, no database and no process. The cheapest
tier: a privacy property the contract decides is tested on the contract."""

import pytest


def test_a_lab_order_carries_only_screened_and_the_sample_age() -> None:
    """Threats DD6 and DD2 (R6). Pass: a lab order carries a yes/no
    `screened` in place of the clinical indication, and no timestamp: the
    laboratory needs the sample's age to judge its values, not the moment the
    general practitioner ordered."""
    from google.protobuf.descriptor import FieldDescriptor

    from web.shared.grpc import messages_pb2

    fields = messages_pb2.LabOrder.DESCRIPTOR.fields_by_name
    assert "clinical_indication" not in fields
    assert fields["screened"].type == FieldDescriptor.TYPE_BOOL
    assert all(
        field.message_type is None
        or field.message_type.full_name != "google.protobuf.Timestamp"
        for field in fields.values()
    )


@pytest.mark.parametrize(
    ("message", "fields"),
    [
        # No patient name, no blood values, no general practitioner: the call's metadata says which practice ordered.
        (
            "LabOrder",
            {
                "sample_id",
                "test",
                "screened",
                "registered_sex",
                "age",
                "sample_age_hours",
            },
        ),
        # Of screening, only whether ferritin is suggested: no score, no reason.
        (
            "LabReport",
            {
                "sample_id",
                "test",
                "results",
                "ferritin_suggested",
                "released_at",
            },
        ),
        # A lab report received, named as both parties know it.
        ("Acknowledgement", {"sample_id", "test"}),
    ],
)
def test_a_message_between_practice_and_hospital_carries_only_these_fields(
    message: str, fields: set[str]
) -> None:
    """Threats DD1 and I2 (R6). Pass: each message between practice and hospital
    carries exactly these fields; a new field fails this until it is added here
    on purpose."""
    from web.shared.grpc import messages_pb2

    descriptor = getattr(messages_pb2, message).DESCRIPTOR
    assert {field.name for field in descriptor.fields} == fields
