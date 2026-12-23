"""Run: python test_leaktrace.py"""
import numpy as np
import leaktrace as L

words = L.layout()
original = L.render(words)
codes = np.stack([L.code(c, len(words)) for c in range(L.CENTRES)])
whatsapp = L.CONDITIONS["WhatsApp"]

marked = L.fake_photo(L.render(words, 1234), np.random.default_rng(1), *whatsapp)
assert L.trace(marked, original, words, codes)[0] == 1234, "marked page not traced"
assert L.trace(L.fake_photo(original, np.random.default_rng(2), *whatsapp), original, words, codes)[0] is None, "unmarked page blamed"
codes[1234] = 0
assert L.trace(marked, original, words, codes)[0] is None, "wrong centre blamed"
print("all checks passed")
