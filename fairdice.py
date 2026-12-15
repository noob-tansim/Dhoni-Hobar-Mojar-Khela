"""
fairdice.py - provably fair dice with commit-reveal (used by the server AND the clients).

Problem: the server rolls the dice. How can a player be sure that the server
did not pick favourable numbers?

Protocol (one "round" = one command that consumes dice, e.g. ROLL):
  1. COMMIT  The server picks a secret random seed and publishes only
             commit = sha256(seed) in every STATE (field "dice_commit").
             The hash hides the seed but binds the server to it.
  2. NONCE   The player sends ROLL {"nonce": "<random hex>"}. The server
             cannot know it in advance, so it could not have chosen a seed
             that is good for this particular roll.
  3. ROLL    dice_i = derive(seed, nonce, i)   (i = 0, 1, ... within the command)
  4. REVEAL  After the command the server publishes the seed in a
             "dice_proof" event and starts a NEW seed (new commit).
  5. VERIFY  Every client checks sha256(seed) == the commit it saw BEFORE the
             roll, and recomputes every roll. Any cheating is detected.

Neither side controls the result alone: the server fixed its seed before it
saw the nonce, and the client does not know the seed when it picks the nonce.

Thread safety: FairDice is NOT thread-safe on its own; the server only uses it
while holding its game lock.
"""
from __future__ import annotations

import hashlib
import secrets

SEED_BYTES = 32           # 256-bit secret seed
MAX_NONCE_LEN = 64
_HEX = set("0123456789abcdef")


def commit_of(seed_hex: str) -> str:
    """The public commitment: sha256 of the raw seed bytes, as hex."""
    return hashlib.sha256(bytes.fromhex(seed_hex)).hexdigest()


def derive(seed_hex: str, nonce: str, counter: int) -> tuple[int, int]:
    """Deterministically turn (seed, nonce, counter) into two dice values 1..6.

    Rejection sampling: a byte is 0..255, and 256 is not a multiple of 6, so
    "byte % 6" would make 1..4 slightly more likely than 5..6. We only use
    bytes < 252 (= 42 * 6), so every face has exactly 42 chances out of 252.
    If a hash ever has fewer than 2 usable bytes we hash it again.
    """
    h = hashlib.sha256(f"{seed_hex}:{nonce}:{counter}".encode("utf-8")).digest()
    dice: list[int] = []
    while True:
        for b in h:
            if b < 252:
                dice.append(b % 6 + 1)
                if len(dice) == 2:
                    return dice[0], dice[1]
        h = hashlib.sha256(h).digest()


def sanitize_nonce(n) -> str:
    """Accept only a lowercase hex string of at most 64 chars; anything else becomes ""."""
    if isinstance(n, str) and len(n) <= MAX_NONCE_LEN and set(n) <= _HEX:
        return n
    return ""


class FairDice:
    """Server-side dice source. Pass `roll` to the engine as its dice callable."""

    def __init__(self, seed_hex: str | None = None):
        self.nonce = ""
        self.counter = 0
        self.rolls: list[list[int]] = []
        self._new_seed(seed_hex)

    def _new_seed(self, seed_hex: str | None = None):
        self.seed = seed_hex or secrets.token_hex(SEED_BYTES)
        self.commit = commit_of(self.seed)

    def begin(self, nonce: str = "") -> None:
        """Start one command: remember the player's nonce, restart the counter."""
        self.nonce = sanitize_nonce(nonce)
        self.counter = 0
        self.rolls = []

    def roll(self) -> tuple[int, int]:
        d = derive(self.seed, self.nonce, self.counter)
        self.counter += 1
        self.rolls.append([d[0], d[1]])
        return d

    def reveal_if_used(self) -> dict | None:
        """If the command consumed dice: return the proof and switch to a fresh seed.

        An unused seed stays secret and is simply used by the next command,
        so the commit the clients hold stays valid.
        """
        if not self.rolls:
            return None
        proof = {"commit": self.commit, "seed": self.seed, "nonce": self.nonce,
                 "rolls": [list(r) for r in self.rolls]}
        self._new_seed()
        self.nonce, self.counter, self.rolls = "", 0, []
        return proof


def verify(proof: dict, expected_commit: str | None = None) -> bool:
    """Client-side check of a dice_proof. Never raises; bad input means False."""
    try:
        seed, commit = proof["seed"], proof["commit"]
        nonce, rolls = proof["nonce"], proof["rolls"]
        if not isinstance(seed, str) or not isinstance(commit, str) or not isinstance(nonce, str):
            return False
        if not isinstance(rolls, list):
            return False
        if commit_of(seed) != commit:
            return False                      # the seed does not match its commitment
        if expected_commit is not None and commit != expected_commit:
            return False                      # not the commitment we saw before the roll
        expected = [list(derive(seed, nonce, i)) for i in range(len(rolls))]
        return expected == [list(r) if isinstance(r, (list, tuple)) else r for r in rolls]
    except (KeyError, TypeError, ValueError):
        return False
