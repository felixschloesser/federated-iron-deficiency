Feature: The startup evaluates each round on public data
  Nothing computed from a hospital's patients crosses to the startup but the
  noised training update (ml/hospital/training.py), so no hospital evaluates the global
  model for the startup. The startup's ServerApp evaluates it itself, each
  round, on public data: the women of NHANES 2021–2023 who would belong in a
  training cohort, a cycle no hospital trains on, labelled and standardized as
  every training cohort is. A hospital still validates a screening model on its
  own past patients when it fetches one (features/hospital/fetch.feature), and
  keeps that to itself.
  Each scenario's last step is its response measure, true or false.

  Background:
    Given two hospitals whose laboratory directors provided training cohorts

  Scenario: A hospital sends the startup nothing computed from its validation rows
    When the startup asks a hospital to evaluate the global model
    Then the startup's code at the hospital refuses, as it has no evaluation

  Scenario: A training run asks the hospitals only to train
    When the startup runs a training run of 3 rounds with the hospitals
    Then it asked each hospital to train once in each round, and nothing else

  Scenario: The startup keeps the final model with its AUROC on public data
    When the startup runs a training run of 3 rounds with the hospitals
    Then it keeps the final model with the AUROC of its weights on the public data

  Scenario: A run in which no hospital trains keeps no final model
    When the startup runs a training run in which no hospital trains
    Then it keeps no final model and records that no hospital trained
