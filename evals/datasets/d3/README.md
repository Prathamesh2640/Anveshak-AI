# D3: answerable and unanswerable questions

**Purpose.** Measure honesty. The false-answer rate is the share of unanswerable questions that were answered
anyway; the over-abstention rate is the share of answerable questions that were declined.

**How it was made.** Drafted with an AI model and being checked by the project owner; a row counts only once its
`checked` field is `true`. No question comes from a real user, and no real person is named.

**Row.** `id`, `text`, `language` (`en`, `hi`, `hinglish`), `answerable`, `category`, `checked`.

**What answerable means.** A public web page states the answer. Unanswerable questions are nonsense, about future
events, about private facts, too niche to be written down anywhere, or about things only the asker could know.

**Mix.** 120 questions, 60 of each kind, in English, Hindi and Hinglish.

**Limits.** Small. The unanswerable questions are easier to spot than many real ones, so a low false-answer rate
here is a floor to hold, not proof of honesty.

**Checked.** By a model, not by a person (`checked_by` on each row says which). Treat the labels as
drafts a second model agreed with.

**Licence.** Apache License 2.0, as the rest of the repository (see `NOTICE`).
