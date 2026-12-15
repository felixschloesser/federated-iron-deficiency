Feature: Screening a CBC
  The deployed screening model screens a CBC only when the practice screened
  it — the practice decides by the shared rule (a CBC ordered for suspected
  anaemia, suspected irritable bowel syndrome or unexplained fatigue is
  screened) and the lab order carries only that yes/no, never the clinical
  indication — in a woman aged 18–49. Only the result and the screening model
  that produced it are stored, never a score: ferritin suggested, ferritin not
  suggested, not screened (outside the screening, never why) or screening
  failed (no usable deployed screening model, or a CBC with a value the
  analyser did not report; which fault, the Models page says).

  Every analysed CBC gets a result and its lab report at once.

  Background:
    Given screening model "1"

  Scenario Outline: The model's decision becomes the result
    Given the laboratory director deployed "1" at threshold 0.5
    And a CBC sample of a woman aged 30 the practice screened
    And the deployed screening model scores the sample <side> the threshold
    When laboratory staff run the analyser
    Then the screening result is "<result>"

    Examples:
      | side  | result                  |
      | above | ferritin suggested      |
      | below | ferritin not suggested  |

  Scenario Outline: The lab report says only whether ferritin is suggested
    Given the laboratory director deployed "1" at threshold 0.5
    And a CBC sample of a woman aged 30 the practice screened
    And the deployed screening model scores the sample <side> the threshold
    When laboratory staff run the analyser
    Then the lab report is released <suggested> ferritin suggested

    Examples:
      | side  | suggested |
      | above | with      |
      | below | without   |

  Scenario Outline: A CBC outside the screening is not eligible, never why
    Given a CBC sample <screened>, gender <gender>, aged <age>
    When laboratory staff run the analyser
    Then the screening result is "not screened"
    And the lab report is released without ferritin suggested

    Examples:
      | screened                     | gender    | age |
      | the practice did not screen  | female | 30  |
      | the practice screened        | male   | 30  |
      | the practice screened        | female | 17  |
      | the practice screened        | female | 50  |
      | the practice did not screen  | male   | 70  |

  Scenario Outline: The age range includes its ends
    Given the laboratory director deployed "1" at threshold 0.5
    And a CBC sample the practice screened, gender female, aged <age>
    When laboratory staff run the analyser
    Then the sample is screened by the model

    Examples:
      | age |
      | 18  |
      | 49  |

  Scenario: The result records the screening model that produced it
    Given the laboratory director deployed "1" at threshold 0.4
    And a CBC sample of a woman aged 30 the practice screened
    When laboratory staff run the analyser
    Then the screening result records screening model "1", its SHA-256 and threshold 0.4

  Scenario: No score is stored
    Given the laboratory director deployed "1" at threshold 0.5
    And a CBC sample of a woman aged 30 the practice screened
    When laboratory staff run the analyser
    Then no stored field of the sample or its screening result holds a score

  Scenario Outline: Without a usable deployed screening model screening fails
    Given <state>
    And a CBC sample of a woman aged 30 the practice screened
    When laboratory staff run the analyser
    Then the screening result is "screening failed"
    And the lab report is released without ferritin suggested

    Examples:
      | state                                            |
      | no screening model has been deployed             |
      | the file of the deployed "1" is a different model than it was |

  Scenario Outline: A CBC with a value the analyser did not report cannot be screened
    Given the laboratory director deployed "1" at threshold 0.5
    And a CBC sample of a woman aged 30 the practice screened
    And the analyser <reports> one CBC value
    When laboratory staff run the analyser
    Then the screening result is "screening failed"
    And the lab report is released without ferritin suggested

    Examples:
      | reports                |
      | reports no value for   |
      | leaves out             |

  Scenario: A ferritin sample is never screened
    Given a ferritin sample of a woman aged 30
    When laboratory staff run the analyser
    Then the sample has no screening result
    And the lab report is released without ferritin suggested
