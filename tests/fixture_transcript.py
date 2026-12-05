# Sample transcript fixture — mimics the caption text yt-dlp returns
# (json3 events flattened to plain text) for a KDX-style investing video.
#
# Covers:
#  1. A positive mention of 10345 ("definitely pick it up").
#  2. A negative mention of 77076 ("avoid", "bad investment").
#  3. A question sentence that must NOT count as positive
#     ("Should you buy 40791?" — no recommendation either way).
#  4. A 4-5 set review: 40879, 40791, 40819 and 40804 all named in one
#     video, each getting its own stance.
#  5. A year (2026) that must NOT be treated as a set number.

SAMPLE_TEXT = (
    "Welcome back to the channel. Today we are looking at the top "
    "retiring LEGO sets for investing in 2026. First up, set 10345, the "
    "Flower Arrangement. This one is a no brainer, I definitely recommend "
    "you pick it up while it is on sale at Walmart, it is a great investment "
    "and I think it will go up in value. Next, set 77076, the Durr Burger "
    "Restaurant. Honestly, I would avoid this one, it is a bad investment "
    "and it is going to underperform. Should you buy 40791? That is the "
    "question a lot of you are asking. Now the Stranger Things figures, "
    "set 40879, I really like these, strong pick, grab them if you see "
    "them. And set 40819, the upscaled racing driver, this is a solid "
    "investment too. Finally set 40804, the Bumblebee robot, I have no "
    "strong feelings either way on this one."
)

# Expected stances from analyse_transcript(SAMPLE_TEXT):
#   10345 -> recommends (positive wording near the mention)
#   77076 -> against    (avoid / bad investment / underperform)
#   40791 -> neutral    (only appears inside the question sentence)
#   40879 -> recommends (strong pick, grab them)
#   40819 -> recommends (solid investment)
#   40804 -> neutral    (no decisive wording)
#   "2026" must NOT appear as a set at all.
EXPECTED = {
    "10345": "recommends",
    "77076": "against",
    "40791": "neutral",
    "40879": "recommends",
    "40819": "recommends",
    "40804": "neutral",
}
