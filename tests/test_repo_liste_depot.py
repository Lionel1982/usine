from usine.repo import writer as W


def test_the_code_comes_first_and_the_listing_stays_small():
    files = [f"tests/t{n:04}.mjs" for n in range(600)] + ["server.js", "src/App.jsx"]
    kept = W.liste_depot(files)
    assert kept[:2] == ["server.js", "src/App.jsx"]
    assert len(kept) == 2 + W.TESTS_MONTRES and kept[-1] == "tests/t0599.mjs"
    assert len("\n".join(W.liste_depot([f"src/{n:05}.js" for n in range(5000)]))) <= W.LISTE_MAX_CHARS
