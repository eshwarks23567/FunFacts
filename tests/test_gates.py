"""Run: python -m tests.test_gates"""
from app.gates import check, find_quote, numbers

PAGE = "Octopuses have three hearts; a systemic heart and two branchial hearts.\nThe giant Pacific octopus lays about 100,000 eggs. It’s largely solitary by nature."
HEARTS = "Octopuses have three hearts"


def why(fact, quote=HEARTS):
    r = check(fact, quote, PAGE)
    return r and r[0]


assert why("Octopuses have three hearts.") is None
assert why("An octopus has 3 hearts!") is None
assert why("A devilfish has three hearts.") is None
assert why("An octopus can lay 100,000 eggs.", "The giant Pacific octopus lays about 100,000 eggs") is None
assert why("An octopus likes to be alone.", "It's largely solitary by nature") is None  # curly quote in the page
assert why("Dr. Smith found that an octopus has three hearts.") is None
assert why("They have three of them.") == "clear"
assert why("An octopus has three hearts. Wow!") == "clear"
assert why("Octopuses have three hearts " + "x" * 140 + ".") == "clear"
assert why("") == "clear"
assert why("Octopuses have nine hearts.") == "true"
assert why("Octopuses have three hearts.", "Octopuses are known to have three hearts") == "true"  # reworded quote
assert why("Octopuses have three hearts.", "hearts") == "true"  # too short to prove anything
assert why("Octopuses have three hearts.", "Octopuses have three hearts ... two branchial hearts") is None
assert why("Octopuses have three hearts.", "Octopuses have three hearts ... made of gold") == "true"
assert "Octopuses have three hearts" in find_quote("octopuses HAVE three hearts", PAGE)  # keeps the page's capitals
assert numbers("thirty-two feet and forty") == {"32", "40"}
assert numbers("1,200.50 and two") == {"1200.5", "2"}
print("gates: all checks passed")
