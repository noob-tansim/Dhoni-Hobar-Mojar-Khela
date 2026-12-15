"""
Tests for fairdice.py - the commit-reveal fair dice (F10).

    python -m unittest tests.test_fairdice -v
"""
import hashlib
import os
import sys
import unittest
from collections import Counter

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

import fairdice  # noqa: E402
from fairdice import FairDice, commit_of, derive, sanitize_nonce, verify  # noqa: E402

SEED = "00" * 31 + "2a"          # a fixed 32-byte seed so the tests are deterministic


class DeriveTest(unittest.TestCase):
    def test_commit_is_sha256_of_seed_bytes(self):
        self.assertEqual(commit_of(SEED), hashlib.sha256(bytes.fromhex(SEED)).hexdigest())

    def test_deterministic(self):
        a = [derive(SEED, "beef", i) for i in range(50)]
        b = [derive(SEED, "beef", i) for i in range(50)]
        self.assertEqual(a, b)
        for d1, d2 in a:
            self.assertIn(d1, range(1, 7))
            self.assertIn(d2, range(1, 7))

    def test_nonce_and_counter_change_the_result(self):
        base = [derive(SEED, "", i) for i in range(30)]
        self.assertNotEqual(base, [derive(SEED, "01", i) for i in range(30)])
        self.assertNotEqual(base, [derive("11" * 32, "", i) for i in range(30)])
        self.assertGreater(len(set(base)), 5)          # the counter really varies the rolls

    def test_matches_the_documented_formula(self):
        """An independent re-implementation of the contract formula (PLAN 4.5)."""
        for counter in range(40):
            h = hashlib.sha256(f"{SEED}:cafe:{counter}".encode()).digest()
            usable = [b % 6 + 1 for b in h if b < 252]
            self.assertEqual(derive(SEED, "cafe", counter), (usable[0], usable[1]))

    def test_rehash_when_a_hash_has_too_few_usable_bytes(self):
        """Bytes >= 252 are rejected (no modulo bias); an all-0xFF hash forces a re-hash."""
        real = hashlib.sha256

        class FakeHash:
            calls = 0

            def __init__(self, data=b""):
                self.data = data

            def digest(self):
                FakeHash.calls += 1
                return b"\xff" * 32 if FakeHash.calls == 1 else real(self.data).digest()

        class FakeHashlib:
            sha256 = FakeHash

        old = fairdice.hashlib
        fairdice.hashlib = FakeHashlib
        try:
            d = derive(SEED, "", 0)
        finally:
            fairdice.hashlib = old
        expected = [b % 6 + 1 for b in real(b"\xff" * 32).digest() if b < 252][:2]
        self.assertEqual(list(d), expected)

    def test_uniform_chi_square(self):
        """60,000 dice in 6 bins. Chi-square with 5 degrees of freedom: 20.5 is the
        p=0.001 point; we allow 30 (p ~ 0.00001) so the test never flakes."""
        faces = Counter()
        doubles = 0
        n_pairs = 30_000
        for i in range(n_pairs):
            d1, d2 = derive(SEED, "a1b2c3", i)
            faces[d1] += 1
            faces[d2] += 1
            doubles += d1 == d2
        n = 2 * n_pairs
        expected = n / 6
        chi2 = sum((faces[f] - expected) ** 2 / expected for f in range(1, 7))
        self.assertEqual(set(faces), set(range(1, 7)))
        self.assertLess(chi2, 30.0, f"dice not uniform: chi2={chi2:.2f}, counts={dict(faces)}")
        self.assertAlmostEqual(doubles / n_pairs, 1 / 6, delta=0.015)   # the two dice are independent


class NonceTest(unittest.TestCase):
    def test_sanitize(self):
        self.assertEqual(sanitize_nonce("abc123"), "abc123")
        self.assertEqual(sanitize_nonce("0" * 64), "0" * 64)
        self.assertEqual(sanitize_nonce(""), "")
        for bad in ("0" * 65, "ABC", "xyz", "12 34", "ab:cd", "অ", None, 123, 1.5, True, ["ab"], {"a": 1}):
            self.assertEqual(sanitize_nonce(bad), "", repr(bad))


class FairDiceTest(unittest.TestCase):
    def test_unused_seed_is_not_revealed(self):
        fd = FairDice(SEED)
        fd.begin("ab")
        self.assertIsNone(fd.reveal_if_used())
        self.assertEqual(fd.commit, commit_of(SEED))       # still the same secret seed

    def test_roll_reveal_verify(self):
        fd = FairDice()
        commit_before = fd.commit
        fd.begin("deadbeef")
        rolls = [fd.roll(), fd.roll()]
        proof = fd.reveal_if_used()
        self.assertEqual(proof["commit"], commit_before)
        self.assertEqual(proof["nonce"], "deadbeef")
        self.assertEqual(proof["rolls"], [list(r) for r in rolls])
        self.assertEqual(commit_of(proof["seed"]), commit_before)
        self.assertNotEqual(fd.commit, commit_before)        # a fresh seed after the reveal
        self.assertTrue(verify(proof))
        self.assertTrue(verify(proof, expected_commit=commit_before))
        self.assertIsNone(fd.reveal_if_used())               # nothing rolled since

    def test_begin_sanitises_the_nonce(self):
        fd = FairDice(SEED)
        fd.begin("NOT-HEX!")
        fd.roll()
        proof = fd.reveal_if_used()
        self.assertEqual(proof["nonce"], "")
        self.assertEqual(proof["rolls"], [list(derive(SEED, "", 0))])

    def _proof(self):
        fd = FairDice(SEED)
        fd.begin("0123")
        fd.roll()
        fd.roll()
        fd.roll()
        return fd.reveal_if_used()

    def test_verify_detects_tampering(self):
        good = self._proof()
        self.assertTrue(verify(good, expected_commit=commit_of(SEED)))

        bad_seed = dict(good, seed=("ff" + good["seed"][2:]))
        self.assertFalse(verify(bad_seed))

        rolls = [list(r) for r in good["rolls"]]
        rolls[1][0] = rolls[1][0] % 6 + 1                  # change one die
        self.assertFalse(verify(dict(good, rolls=rolls)))
        self.assertFalse(verify(dict(good, rolls=good["rolls"] + [[1, 1]])))   # an extra roll

        self.assertFalse(verify(dict(good, commit="00" * 32)))                   # tampered commit
        self.assertFalse(verify(good, expected_commit="00" * 32))                # not what we were shown
        self.assertFalse(verify(dict(good, nonce="0124")))                       # other nonce

    def test_verify_never_raises(self):
        for junk in ({}, {"seed": "zz", "commit": "x", "nonce": "", "rolls": []},
                     {"seed": 5, "commit": "x", "nonce": "", "rolls": []},
                     {"seed": SEED, "commit": commit_of(SEED), "nonce": "", "rolls": "1,2"},
                     {"seed": SEED, "commit": commit_of(SEED), "nonce": None, "rolls": []},
                     {"seed": SEED, "commit": commit_of(SEED), "nonce": "", "rolls": [5]}):
            self.assertFalse(verify(junk), junk)


if __name__ == "__main__":
    unittest.main()
