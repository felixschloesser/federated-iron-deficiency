Feature: Screening models at each hospital
  When the laboratory director fetches a screening model (features/hospital/fetch.feature),
  the hospital's web app stores it in the screening-models folder: a new file named
  after its training run's ID, never overwriting one, with the AUROC on public data the startup sent,
  and its local validation on this hospital's validation and test splits, which no
  training run trained on: at each distinct score of the validation split, where its
  counts change, a confusion matrix on the validation split (which picks the
  threshold) and on the test split (which reports it), and AUROC on the test split. The
  training run sets no threshold. Its metadata holds only this hospital's local validation and the
  AUROC on public data, never another hospital's metrics. A file is read whole:
  one that lacks a part reads as no screening model.

  Background:
    Given a training cohort of 200 past patients with both labels

  Scenario: Each run's screening model is a file of its own
    When the hospital stores the screening model of run 11
    Then the hospital holds "11.pt"
    And it holds the weights, run ID, when it was stored, the AUROC on public data and the local validation
    And it holds no threshold

  Scenario: Local validation is a confusion matrix on each split at each score of the validation split, and AUROC
    When the hospital stores the screening model of run 11
    Then its local validation holds the four counts of its validation and test splits at each distinct score of the validation split
    And an AUROC

  Scenario: A hospital learns no other hospital's metrics
    When the hospital stores the screening model of run 11
    Then its AUROC on public data is exactly the one the startup sent

  Scenario: The web app never reads half a screening model
    Given the disk fills up while the screening model of run 11 is written
    When the hospital stores the screening model of run 11
    Then storing it fails
    And the hospital holds no screening model

  Scenario: A fetched screening model is stored under its training run's ID
    When the hospital receives the screening model of run 11
    Then the hospital holds "11.pt"

  Scenario: A screening model fetched again is kept as it was
    Given the hospital received the screening model of run 11
    When the hospital receives the screening model of run 11 again
    Then receiving it succeeds
    And "11.pt" is unchanged

  Scenario: Other weights fetched under a stored run's ID are refused
    Given the hospital received the screening model of run 11
    When the hospital receives other weights as the screening model of run 11
    Then receiving it is refused
    And "11.pt" is unchanged
