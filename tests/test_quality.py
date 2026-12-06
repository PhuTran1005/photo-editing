"""Edit quality: focus generation, precise face protection, color and grain matching, smart masks."""

import numpy as np

from portrait_studio import imaging
from portrait_studio.imaging import BACKGROUND, CLOTH, FEATURES, HAIR, NECK, SKIN


def portrait_labels(s=600):
    """Synthetic parse map: background, hair, face (skin + features), neck, clothes."""
    lab = np.full((s, s), BACKGROUND, np.uint8)
    yy, xx = np.mgrid[0:s, 0:s]
    head = ((xx - s / 2) / (s * 0.2)) ** 2 + ((yy - s * 0.38) / (s * 0.26)) ** 2 <= 1
    lab[head] = HAIR
    face = ((xx - s / 2) / (s * 0.16)) ** 2 + ((yy - s * 0.42) / (s * 0.21)) ** 2 <= 1
    lab[face] = SKIN
    lab[(np.abs(xx - s / 2) < s * 0.05) & (np.abs(yy - s * 0.42) < s * 0.03)] = FEATURES
    lab[(np.abs(xx - s / 2) < s * 0.07) & (yy > s * 0.62) & (yy < s * 0.75)] = NECK
    lab[yy >= s * 0.75] = CLOTH
    return lab


def test_focus_crop_targets_selection_at_full_resolution():
    sel = np.zeros((1000, 1000), bool)
    sel[800:980, 200:800] = True                     # a clothing strip at the bottom
    x0, y0, x1, y1, gw, gh = imaging.focus_crop(sel, 512)
    assert x0 <= 200 and x1 >= 800 and y0 <= 800 and y1 >= 980
    assert (x1 - x0) * (y1 - y0) < 0.7 * 1000 * 1000    # smaller than the frame
    assert gw % 64 == 0 and gh % 64 == 0 and 384 <= gw <= 768 and 384 <= gh <= 768
    assert 0.5 <= (x1 - x0) / (y1 - y0) <= 2.0
    assert abs((x1 - x0) / (y1 - y0) - gw / gh) < 0.08    # no visible stretching
    full = np.ones((1000, 1000), bool)
    assert imaging.focus_crop(full, 512) == (0, 0, 1000, 1000, 512, 512)


def test_precise_protection_keeps_every_face_pixel():
    s = 600
    rng = np.random.default_rng(0)
    base = rng.integers(0, 256, (s, s, 3), dtype=np.uint8)
    mask = np.full((s, s), 255, np.uint8)               # user selected everything
    labels = portrait_labels(s)
    inputs = imaging.prepare_generation(base, mask, (0, 0, s), 512, labels=labels, protect_face=True)
    assert inputs.protected_face and inputs.precise_face
    gen = np.zeros((inputs.height, inputs.width, 3), np.uint8)
    out = imaging.composite(base, gen, inputs)
    face = np.isin(labels, imaging.FACE_CATEGORIES)
    assert np.array_equal(out[face], base[face])
    assert (out[labels == BACKGROUND] != base[labels == BACKGROUND]).any()


def test_color_match_removes_tint():
    rng = np.random.default_rng(1)
    orig = np.clip(rng.normal(150, 20, (200, 200, 3)), 0, 255).astype(np.float32)
    regen = np.zeros((200, 200), bool)
    regen[60:140, 60:140] = True
    tinted = orig.copy()
    tinted[..., 0] += 25                                # the model drifted toward red everywhere
    fixed = imaging.match_color(tinted, orig, regen)
    ring = imaging._ring(regen, 10)
    before = np.abs(tinted[ring].mean(0) - orig[ring].mean(0)).max()
    after = np.abs(fixed[ring].mean(0) - orig[ring].mean(0)).max()
    assert after < before * 0.4


def test_grain_match_adds_texture_to_smooth_output():
    rng = np.random.default_rng(2)
    orig = np.clip(128 + rng.normal(0, 6, (200, 200, 3)), 0, 255).astype(np.float32)
    gen = np.full((200, 200, 3), 128, np.float32)       # airbrushed
    regen = np.zeros((200, 200), bool)
    regen[50:150, 50:150] = True
    out = imaging.match_grain(gen, orig, regen, seed=3)
    assert out[60:140, 60:140].std() > 2.0
    again = imaging.match_grain(gen, orig, regen, seed=3)
    assert np.array_equal(out, again)                   # deterministic per seed


def test_label_masks():
    s = 600
    labels = portrait_labels(s)
    rgb = np.full((s, s, 3), 200, np.uint8)
    cloth = imaging.clothing_from_labels(labels, rgb)
    assert cloth[int(s * 0.9), s // 2] == 255 and cloth[int(s * 0.42), s // 2] == 0
    assert cloth[int(s * 0.72), s // 2] == 255        # lower neck: room for a new collar
    assert not cloth[np.isin(labels, imaging.FACE_CATEGORIES + (HAIR,))].any()
    bg = imaging.background_from_labels(labels, rgb)
    assert bg[10, 10] > 200
    assert (bg[np.isin(labels, imaging.FACE_CATEGORIES)] == 0).all()


def test_composite_outside_mask_untouched_with_matching():
    rng = np.random.default_rng(4)
    base = rng.integers(0, 256, (700, 700, 3), dtype=np.uint8)
    mask = np.zeros((700, 700), np.uint8)
    mask[500:690, 100:600] = 255
    inputs = imaging.prepare_generation(base, mask, (0, 0, 700), 512, protect_face=False)
    gen = rng.integers(0, 256, (inputs.height, inputs.width, 3), dtype=np.uint8)
    out = imaging.composite(base, gen, inputs, seed=5)
    untouched = inputs.blend <= 0
    assert np.array_equal(out[untouched], base[untouched])


def test_hair_edge_loses_old_background_color():
    """A kept hair edge pixel that is half old-white-background turns half new-grey-background."""
    s = 300
    labels = np.full((s, s), BACKGROUND, np.uint8)
    labels[:, :150] = HAIR
    rgb = np.full((s, s, 3), 255, np.uint8)        # white backdrop
    rgb[:, :148] = 20                              # dark hair
    rgb[:, 148:150] = 138                          # anti-aliased edge: half hair, half white
    mask = np.zeros((s, s), np.uint8)
    mask[:, 150:] = 255                            # replace the background
    inputs = imaging.prepare_generation(rgb, mask, (0, 0, s), 512, labels=labels, protect_face=True,
                                        protect_hair=True)
    assert inputs.decon is not None
    gen = np.full((inputs.height, inputs.width, 3), 120, np.uint8)   # new grey backdrop
    x0, _, x1, _ = inputs.crop
    edge = round((150 - x0) * inputs.width / (x1 - x0))
    gen[:, edge:edge + 3] = 250                    # the light outline inpainting models draw at the mask edge
    out = imaging.composite(rgb, gen, inputs, color_match=False, grain=False)
    assert out[150, 100, 0] == 20                  # hair interior untouched
    assert 55 <= out[150, 149, 0] <= 85            # half hair + half new grey (0.5*20 + 0.5*120 = 70)
    assert out[150, 150:160, 0].max() <= 125       # no bright rim on the background side
    assert out[150, 250, 0] < 140                  # background replaced


def test_hair_edge_next_to_kept_background_unchanged():
    """Only the edges that touch the replaced background are color-corrected."""
    s = 300
    labels = np.full((s, s), BACKGROUND, np.uint8)
    labels[:, :150] = HAIR
    rgb = np.full((s, s, 3), 255, np.uint8)
    rgb[:, :148] = 20
    rgb[:, 148:150] = 138
    mask = np.zeros((s, s), np.uint8)
    mask[200:, 150:] = 255                         # replace only the bottom of the background
    inputs = imaging.prepare_generation(rgb, mask, (0, 0, s), 512, labels=labels, protect_face=True,
                                        protect_hair=True, focus=False)
    gen = np.full((inputs.height, inputs.width, 3), 120, np.uint8)
    out = imaging.composite(rgb, gen, inputs, color_match=False, grain=False)
    assert np.array_equal(out[:150, :170], rgb[:150, :170])   # edge beside the kept white backdrop
    assert out[280, 149, 0] < 130                              # edge beside the new backdrop corrected
