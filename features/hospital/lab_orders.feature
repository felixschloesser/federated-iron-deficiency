Feature: Lab orders in, lab reports out, practice by practice
  The hospital records the lab orders of each practice it works with,
  known by its name, and lets each practice fetch the lab
  reports of its own lab orders until the practice acknowledges them.
  The gRPC endpoint that carries both is tested in tests/hospital/test_grpc_server.py.

  Background:
    Given hospital "AZ Diest" knows practices "De Ceder" and "De Berk"

  Scenario: The same lab order received twice is recorded once
    Given practice "De Ceder" sent a lab order for a CBC on sample "135318"
    When practice "De Ceder" sends a lab order for a CBC on sample "135318"
    Then "AZ Diest" has one test request on sample "135318"

  Scenario: A lab order sent again with a different value is refused
    The practice believes its correction went through unless the hospital says
    otherwise; the hospital keeps the values it first received.
    Given practice "De Ceder" sent a lab order for a CBC on sample "135318"
    When practice "De Ceder" sends a lab order for a CBC on sample "135318" with age 33
    Then the lab order is refused with code "conflicting_order" on "age"
    And "AZ Diest" holds the test request on sample "135318" with age 32

  Scenario: The same lab order sent again changes nothing
    Given practice "De Ceder" sent a lab order for a CBC on sample "135318"
    When practice "De Ceder" sends a lab order for a CBC on sample "135318" with age 32
    Then "AZ Diest" has one test request on sample "135318"
    And "AZ Diest" holds the test request on sample "135318" with age 32

  Scenario: The same sample ID from two practices is two samples
    Given practice "De Ceder" sent a lab order for a CBC on sample "135318"
    When practice "De Berk" sends a lab order for a CBC on sample "135318"
    Then "AZ Diest" has two samples with sample ID "135318"

  Scenario: A lab order not yet analysed has no lab report to fetch
    Given practice "De Ceder" sent a lab order for a CBC on sample "135318"
    Then practice "De Ceder" fetches no lab reports

  Scenario: A practice fetches the lab reports of its own lab orders only
    Given "AZ Diest" released a lab report on sample "135318" of practice "De Ceder"
    Then practice "De Ceder" fetches the lab report on sample "135318"
    And practice "De Berk" fetches no lab reports

  Scenario: An acknowledged lab report is fetched no more
    Given "AZ Diest" released a lab report on sample "135318" of practice "De Ceder"
    When practice "De Ceder" acknowledges the lab report on sample "135318"
    Then practice "De Ceder" fetches no lab reports

  Scenario: A practice cannot acknowledge another practice's lab report
    Given "AZ Diest" released a lab report on sample "135318" of practice "De Ceder"
    When practice "De Berk" acknowledges the lab report on sample "135318"
    Then practice "De Ceder" fetches the lab report on sample "135318"

  Scenario: An acknowledgement naming one lab report twice is refused
    Given "AZ Diest" released a lab report on sample "135318" of practice "De Ceder"
    When practice "De Ceder" acknowledges the lab report on sample "135318" twice
    Then acknowledging is refused as naming a lab report twice
    And practice "De Ceder" fetches the lab report on sample "135318"

  Scenario: A CBC order that does not say whether it is screened is refused
    The hospital screens what the practice says to screen; a CBC order
    without that yes or no would quietly go unscreened.
    When practice "De Ceder" sends a lab order for a CBC on sample "135318" that does not say whether it is screened
    Then the lab order is refused with code "screened_required"
    And "AZ Diest" has no test request on sample "135318"

  Scenario: A ferritin order that says whether it is screened is refused
    When practice "De Ceder" sends a lab order for ferritin on sample "135318" that says it is screened
    Then the lab order is refused with code "screened_not_for_ferritin"
    And "AZ Diest" has no test request on sample "135318"

  Scenario: A practice opts one of its samples out of training
    A patient tells her general practitioner that her records may train no
    model. The practice knows which samples are hers; the laboratory learns
    only that this sample's results stay out of every training cohort. It
    keeps no time of it: a patient's samples are opted out together, and the
    time would say which samples are one patient's.
    Given practice "De Ceder" sent a lab order for a CBC on sample "135318"
    When practice "De Ceder" opts sample "135318" out of training
    Then "AZ Diest" holds sample "135318" of practice "De Ceder" as opted out of training

  Scenario: Opting a sample out again changes nothing
    Given practice "De Ceder" sent a lab order for a CBC on sample "135318"
    And practice "De Ceder" opted sample "135318" out of training
    When practice "De Ceder" opts sample "135318" out of training
    Then "AZ Diest" holds sample "135318" of practice "De Ceder" as opted out of training

  Scenario: A practice cannot opt out another practice's sample
    Given practice "De Ceder" sent a lab order for a CBC on sample "135318"
    When practice "De Berk" opts sample "135318" out of training
    Then opting out is refused as naming an unknown sample
    And "AZ Diest" holds sample "135318" of practice "De Ceder" as not opted out

  Scenario: A practice whose name makes a registered practice's slug is refused
    When hospital "AZ Diest" registers practice "De-Ceder"
    Then registering is refused as a slug taken
