Feature: Opting out of training
  A patient can tell the practice that her records may train no model. The
  practice records the standing choice on the patient, one-way for now, and
  tells every laboratory she has samples at, one request per sample, so no
  message says which samples are one patient's. A sample's opt-out follows its
  lab order: the laboratory cannot mark a sample it does not know.

  Background:
    Given general practitioner "Dr. Demo A" with patient "Test Patient 1", registered sex female, aged 32
    And "Dr. Demo A" collected a sample from "Test Patient 1"

  Scenario: Opting out is a standing choice
    When "Test Patient 1" opts out of training
    Then "Test Patient 1" is opted out of training since the current time

  Scenario: Opting out again keeps when it was first chosen
    Given "Test Patient 1" opted out of training
    When "Test Patient 1" opts out of training an hour later
    Then "Test Patient 1" is opted out of training since the first time

  Scenario: A sample's opt-out waits for its lab order
    Given "Test Patient 1" opted out of training
    Then no sample of "Test Patient 1" awaits its opt-out
    When "Dr. Demo A" orders a CBC for "Test Patient 1" with indication unexplained fatigue
    Then no sample of "Test Patient 1" awaits its opt-out
    When the laboratory confirms the lab order
    Then the sample of "Test Patient 1" awaits its opt-out

  Scenario: A confirmed opt-out is sent no more
    Given "Test Patient 1" opted out of training
    And "Dr. Demo A" ordered a CBC for "Test Patient 1" with indication unexplained fatigue
    And the laboratory confirmed the lab order
    When the laboratory confirms the sample's opt-out
    Then no sample of "Test Patient 1" awaits its opt-out

  Scenario: The practice sees for how many samples a laboratory confirmed the opt-out
    A sample whose lab order the laboratory has not confirmed counts as not
    confirmed: the laboratory does not know it yet.
    Given "Dr. Demo A" ordered a CBC for "Test Patient 1" with indication unexplained fatigue
    And the laboratory confirmed the lab order
    And "Test Patient 1" opted out of training
    And the laboratory confirmed the sample's opt-out
    And "Dr. Demo A" collected a sample from "Test Patient 1"
    Then a laboratory confirmed the opt-out of "Test Patient 1" for 1 of 2 samples

  Scenario: A sample whose lab orders the laboratory rejected is left out
    The laboratory never learns such a sample, so its opt-out can never be
    confirmed. A sample whose lab order merely waits still counts.
    Given "Dr. Demo A" ordered a CBC for "Test Patient 1" with indication unexplained fatigue
    And the laboratory confirmed the lab order
    And "Test Patient 1" opted out of training
    And the laboratory confirmed the sample's opt-out
    And "Dr. Demo A" collected a sample from "Test Patient 1"
    And "Dr. Demo A" ordered a CBC for "Test Patient 1" with indication unexplained fatigue
    And the laboratory rejected the lab order
    And "Dr. Demo A" collected a sample from "Test Patient 1"
    And "Dr. Demo A" ordered a CBC for "Test Patient 1" with indication unexplained fatigue
    Then a laboratory confirmed the opt-out of "Test Patient 1" for 1 of 2 samples

  Scenario: The opt-out goes to each laboratory she has samples at, once
    Given "Dr. Demo A" collected a sample from "Test Patient 1" for laboratory "UZ Leuven"
    And "Dr. Demo A" collected a sample from "Test Patient 1"
    And "Dr. Demo A" collected a sample from "Other Patient" for laboratory "AZ Gent"
    Then the opt-out of "Test Patient 1" goes to "Test Laboratory" and "UZ Leuven"
