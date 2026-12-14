Feature: A training run trains on one training cohort per hospital
  The startup's code at a hospital (its ClientApp) trains only on the training
  cohort the hospital's laboratory director provided
  (features/hospital/training_cohort.feature). It notes which one in a run's
  first round; if the director withdraws or replaces it during the run, the
  hospital's next round fails rather than train on another cohort, and the
  run goes on without that hospital.
  Each scenario's last step is its response measure, true or false.

  Background:
    Given a hospital whose laboratory director provided the training cohort

  Scenario: A run trains on the provided training cohort
    When the startup's code at the hospital reads the training cohort in a run's first round
    Then it reads the provided training cohort's rows

  Scenario: A run's later round reads the same training cohort
    Given the startup's code at the hospital read the training cohort in a run's first round
    When it reads the training cohort in the run's next round
    Then it reads the provided training cohort's rows

  Scenario Outline: A change to the training cohort during a run fails the hospital's next round
    Given the startup's code at the hospital read the training cohort in a run's first round
    And the laboratory director <change>
    When it reads the training cohort in the run's next round
    Then reading fails, naming "<reason>"

    Examples:
      | change                                                       | reason                        |
      | withdrew the training cohort                                 | no training cohort            |
      | provided a new training cohort after new lab records arrived | training cohort changed       |

  Scenario: A hospital without a provided training cohort takes no part
    Given the laboratory director withdrew the training cohort
    When the startup's code at the hospital reads the training cohort in a run's first round
    Then reading fails, naming "no training cohort"

  Scenario: A new run trains on the training cohort provided since
    Given the startup's code at the hospital read the training cohort in a run's first round
    And the laboratory director provided a new training cohort after new lab records arrived
    When the startup's code at the hospital reads the training cohort in another run's first round
    Then it reads the provided training cohort's rows

  # The promise: over all training, whatever someone suspects about whether a
  # patient's record was used, what the training reveals raises those odds at
  # most tenfold, an epsilon of ln 10 at delta 1e-5. Each run spends half of it,
  # so a patient's record trains two runs: a training and a retraining.

  Scenario Outline: Every run spends half the promise, whatever its cohort and configuration
    When a run of <rounds> rounds of <epochs> local epochs trains on a training cohort of <past patients> past patients
    Then the run spends an epsilon of ln 10 / 2, at most 0.01 below it

    Examples:
      | past patients | rounds | epochs |
      | 500           | 3      | 1      |
      | 855           | 3      | 1      |
      | 4283          | 3      | 1      |
      | 4283          | 10     | 5      |

  Scenario: A smaller training cohort trains with more noise
    When a run of 3 rounds of 1 local epochs trains on a training cohort of 855 past patients
    And a run of 3 rounds of 1 local epochs trains on a training cohort of 4283 past patients
    Then the first run's noise is larger than the second's

  Scenario: A longer run trains with more noise
    When a run of 3 rounds of 1 local epochs trains on a training cohort of 855 past patients
    And a run of 10 rounds of 5 local epochs trains on a training cohort of 855 past patients
    Then the first run's noise is smaller than the second's

  Scenario: A run's first round records what the run spends of the hospital's privacy budget
    When run "1" trains its first round at the hospital
    Then the hospital's privacy budget spent is ln 10 / 2

  Scenario: A later round of the same run does not count again
    Given run "1" trained its first round at the hospital
    When run "1" trains its next round at the hospital
    Then the hospital's privacy budget spent is ln 10 / 2

  Scenario: A third run at a hospital is refused
    Given run "1" trained its first round at the hospital
    And run "2" trained its first round at the hospital
    When run "3" trains its first round at the hospital
    Then training is refused, naming "privacy budget"
    And the hospital's privacy budget spent is ln 10

  Scenario: Providing the training cohort again does not reset the budget spent
    Given run "1" trained its first round at the hospital
    And run "2" trained its first round at the hospital
    And the laboratory director provided a new training cohort after new lab records arrived
    When run "3" trains its first round at the hospital
    Then training is refused, naming "privacy budget"
    And the hospital's privacy budget spent is ln 10
