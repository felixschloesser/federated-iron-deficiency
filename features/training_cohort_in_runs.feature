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
  # patient's record was used, the weights a hospital sends raise those odds at
  # most tenfold, an epsilon of ln 10 at delta 1e-5. Each run spends half of it
  # on every lab record in its training cohort, so a lab record trains in two
  # runs at most: a training and a retraining. Records that arrive later bring
  # their own budget.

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

  Scenario: A run's first round is charged to the training cohort
    When run "1" trains its first round at the hospital
    Then the training cohort's most charged lab record has been charged 1 run

  Scenario: A later round of the same run does not count again
    Given run "1" trained its first round at the hospital
    When run "1" trains its next round at the hospital
    Then the training cohort's most charged lab record has been charged 1 run

  Scenario: A cohort is not used for more runs than its records allow
    Given run "1" trained its first round at the hospital
    And run "2" trained its first round at the hospital
    When run "3" trains its first round at the hospital
    Then training is refused, naming "runs its lab records allow"
    And the training cohort's most charged lab record has been charged 2 runs

  Scenario: Two runs charged at once do not both take the last run
    Given run "1" trained its first round at the hospital
    When runs "2" and "3" train their first rounds at the hospital at once
    Then exactly one of them is refused, naming "runs its lab records allow"
    And the training cohort's most charged lab record has been charged 2 runs

  Scenario: A lab record used in two runs is left out when the cohort is provided again
    Given run "1" trained its first round at the hospital
    And run "2" trained its first round at the hospital
    And lab records of 530 more eligible past patients arrived, 20 of them iron deficient
    When the laboratory director provides the training cohort
    Then the training cohort holds 530 past patients
    And providing leaves out 520 past patients whose lab records trained in two runs

  Scenario: Providing is refused, naming the spent budget, once every lab record has trained in two runs
    Given run "1" trained its first round at the hospital
    And run "2" trained its first round at the hospital
    When the laboratory director tries to provide the training cohort
    Then providing is refused with code "budget_spent"
    And the refusal says "a training cohort needs lab records that have not"

  Scenario: New lab records can train after older ones are exhausted
    Given run "1" trained its first round at the hospital
    And run "2" trained its first round at the hospital
    And lab records of 530 more eligible past patients arrived, 20 of them iron deficient
    And the laboratory director provided the training cohort
    When run "3" trains its first round at the hospital
    Then the training cohort's most charged lab record has been charged 1 run

  Scenario: An opt-out of a past patient in the training cohort is counted since it was provided
    Given run "1" trained its first round at the hospital
    And run "2" trained its first round at the hospital
    And lab records of 530 more eligible past patients arrived, 20 of them iron deficient
    And the laboratory director provided the training cohort
    When the practice opts out the sample of a past patient in the training cohort
    Then the provided training cohort holds 1 past patients opted out of training since

  Scenario: An opt-out of a past patient left out as spent is not counted
    Given run "1" trained its first round at the hospital
    And run "2" trained its first round at the hospital
    And lab records of 530 more eligible past patients arrived, 20 of them iron deficient
    And the laboratory director provided the training cohort
    When the practice opts out the sample of a past patient left out as spent
    Then the provided training cohort holds 0 past patients opted out of training since

  Scenario: Providing the training cohort again after one run does not reset what its lab records spent
    Re-providing after an opt-out must not reset what the other lab records
    have spent, or two runs on cohorts that differ by one patient could single
    them out. The ledger counts per lab record, by a hash of its values, so the
    new cohort finds the same keys.
    Given run "1" trained its first round at the hospital
    And the laboratory director provided a new training cohort after new lab records arrived
    And run "2" trained its first round at the hospital
    When run "3" trains its first round at the hospital
    Then training is refused, naming "runs its lab records allow"
    And the training cohort's most charged lab record has been charged 2 runs

  Scenario: The same training cohort provided again counts the runs it was charged before
    Given run "1" trained its first round at the hospital
    And the laboratory director withdrew the training cohort
    And the laboratory director provided the training cohort
    When run "2" trains its first round at the hospital
    Then the training cohort's most charged lab record has been charged 2 runs

  Scenario: A run that restarted on another training cohort is charged to it too
    A SuperNode restart loses the run's note of its training cohort, so the run
    can train on a cohort the director provided since. It spends that cohort's
    lab records' budget too.
    Given run "1" trained its first round at the hospital
    And the laboratory director provided a new training cohort after new lab records arrived
    When run "1" trains its next round at the hospital
    Then the training cohort's most charged lab record has been charged 1 run

  Scenario: A run charged to two training cohorts counts once for a lab record in both
    A lab record in both trained in that run once, and the budget is per run.
    Given run "1" trained its first round at the hospital
    And the laboratory director provided a new training cohort after new lab records arrived
    And run "1" trained its next round at the hospital
    And lab records of 10 more eligible past patients arrived, 5 of them iron deficient
    When the laboratory director provides the training cohort
    Then the training cohort holds 535 past patients
    And providing leaves out 0 past patients whose lab records trained in two runs

  Scenario: Two training cohorts that overlap share the overlapping lab records' budget
    Given run "1" trained its first round at the hospital
    And the laboratory director provided a new training cohort after new lab records arrived
    When run "2" trains its first round at the hospital
    Then the lab records of the first training cohort have been charged 2 runs
    And the lab records only the second training cohort holds have been charged 1 run

  Scenario: A lab record at the limit makes a charge refuse, though the training cohort is new
    A training cohort of a SHA-256 the ledger has not seen can still hold a lab
    record that has trained in two runs; the charge refuses it and charges none.
    Given run "1" trained its first round at the hospital
    And run "2" trained its first round at the hospital
    And a training cohort holding a lab record that trained in two runs is in the folder
    When run "3" trains its first round at the hospital
    Then training is refused, naming "runs its lab records allow"
    And run "3" has charged no lab record

  Scenario: A restarted run's rounds still count
    A SuperNode restart empties Flower's state, so the rounds a run trained are
    counted in the ledger's folder.
    Given run "1" trained 2 rounds of 3 stated at the hospital
    When run "1" trains a round after a restart
    Then the run had trained 2 rounds before it
    When run "1" trains a round after a restart
    Then training is refused, naming "has trained 3"
