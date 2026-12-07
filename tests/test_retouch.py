"""Instant touch-ups: only skin / hair pixels change, eyes and lips keep their detail, zero does nothing."""

import cv2
import numpy as np

from portrait_studio import imaging
from portrait_studio.imaging import BACKGROUND, EYES, HAIR, LIPS, NECK, SKIN
from portrait_studio.retouch import TouchUp, TouchUpEngine


def _portrait(s=300, pad=20):
    """A synthetic portrait inside a larger photo: textured skin with dark spots, eyes, lips, dark hair."""
    rng = np.random.default_rng(3)
    yy, xx = np.mgrid[0:s, 0:s]
    labels = np.full((s, s), BACKGROUND, np.uint8)
    face = ((xx - s / 2) / (s * 0.28)) ** 2 + ((yy - s * 0.5) / (s * 0.36)) ** 2 < 1
    labels[face] = SKIN
    labels[(yy > s * 0.82) & (np.abs(xx - s / 2) < s * 0.12)] = NECK
    hair = ((xx - s / 2) / (s * 0.33)) ** 2 + ((yy - s * 0.3) / (s * 0.25)) ** 2 < 1
    labels[hair & (yy < s * 0.3)] = HAIR
    eyes = ((np.abs(xx - s / 2) - s * 0.1) / (s * 0.04)) ** 2 + ((yy - s * 0.45) / (s * 0.02)) ** 2 < 1
    labels[eyes] = EYES
    lips = ((xx - s / 2) / (s * 0.08)) ** 2 + ((yy - s * 0.68) / (s * 0.025)) ** 2 < 1
    labels[lips] = LIPS
    crop = np.full((s, s, 3), 235, np.float32)
    skin = np.isin(labels, (SKIN, NECK))
    crop[skin] = (215, 170, 145)
    texture = cv2.GaussianBlur(rng.normal(0, 1, (s, s)).astype(np.float32), (0, 0), 1.2)
    crop[skin] += (texture / texture.std() * 7)[skin][:, None]    # pores and uneven patches
    crop[labels == HAIR] = (35, 28, 25)
    crop[labels == EYES] = (40, 30, 30)
    crop[labels == LIPS] = (180, 90, 95)
    spots = [(int(s * 0.38), int(s * 0.6)), (int(s * 0.62), int(s * 0.58)), (int(s * 0.5), int(s * 0.3) + 20)]
    for cx, cy in spots:
        cv2.circle(crop, (cx, cy), 3, (150, 100, 85), -1)          # small dark-red blemishes on the cheeks
    crop = np.clip(crop, 0, 255).astype(np.uint8)
    photo = np.full((s + 2 * pad, s + 2 * pad, 3), 90, np.uint8)
    photo[pad:pad + s, pad:pad + s] = crop
    return photo, (pad, pad, s), labels, spots


def test_nothing_selected_changes_nothing():
    photo, frame, labels, _ = _portrait()
    eng = TouchUpEngine(photo, frame, labels)
    assert np.array_equal(eng.render(TouchUp()), photo)
    assert not TouchUp(hair_color="chestnut", hair_amount=0).active()


def test_smoothing_softens_skin_and_keeps_features():
    photo, frame, labels, _ = _portrait()
    x, y, s = frame
    out = TouchUpEngine(photo, frame, labels).render(TouchUp(smooth=1.0))
    crop, new = photo[y:y + s, x:x + s], out[y:y + s, x:x + s]
    cheek = cv2.erode((labels == SKIN).astype(np.uint8), np.ones((15, 15), np.uint8)) > 0
    assert new[cheek].astype(float).std(0).mean() < 0.7 * crop[cheek].astype(float).std(0).mean()
    keep = ~cv2.dilate(np.isin(labels, (SKIN, NECK)).astype(np.uint8), np.ones((5, 5), np.uint8)).astype(bool)
    assert np.array_equal(new[keep], crop[keep])                 # eyes, lips, hair, background untouched
    out_mask = np.ones(photo.shape[:2], bool)
    out_mask[y:y + s, x:x + s] = False
    assert np.array_equal(out[out_mask], photo[out_mask])        # outside the frame untouched


def test_blemishes_are_removed():
    photo, frame, labels, spots = _portrait()
    x, y, s = frame
    out = TouchUpEngine(photo, frame, labels).render(TouchUp(blemish=0.8))
    for cx, cy in spots[:2]:
        before = int(photo[y + cy, x + cx].astype(int).sum())
        after = int(out[y + cy, x + cx].astype(int).sum())
        skin = 215 + 170 + 145
        assert abs(after - skin) < 0.4 * abs(before - skin), (before, after)


def test_hair_recolor_changes_only_hair():
    photo, frame, labels, _ = _portrait()
    x, y, s = frame
    out = TouchUpEngine(photo, frame, labels).render(TouchUp(hair_color="auburn", hair_amount=1.0))
    crop, new = photo[y:y + s, x:x + s], out[y:y + s, x:x + s]
    hair = cv2.erode((labels == HAIR).astype(np.uint8), np.ones((7, 7), np.uint8)) > 0
    before = cv2.cvtColor(crop, cv2.COLOR_RGB2LAB)[hair].astype(float).mean(0)
    after = cv2.cvtColor(new, cv2.COLOR_RGB2LAB)[hair].astype(float).mean(0)
    assert after[1] > before[1] + 10                              # redder
    far = ~cv2.dilate((labels == HAIR).astype(np.uint8), np.ones((9, 9), np.uint8)).astype(bool)
    assert np.array_equal(new[far], crop[far])


def test_brighten_and_eyes_teeth_stay_in_the_face():
    photo, frame, labels, _ = _portrait()
    x, y, s = frame
    out = TouchUpEngine(photo, frame, labels).render(TouchUp(brighten=1.0, eyes_teeth=1.0, even=1.0))
    crop, new = photo[y:y + s, x:x + s], out[y:y + s, x:x + s]
    cheek = cv2.erode((labels == SKIN).astype(np.uint8), np.ones((15, 15), np.uint8)) > 0
    assert new[cheek].astype(float).mean() > crop[cheek].astype(float).mean() + 3
    bg = cv2.erode((labels == BACKGROUND).astype(np.uint8), np.ones((21, 21), np.uint8)) > 0
    assert np.abs(new[bg].astype(int) - crop[bg].astype(int)).max() <= 2     # no glow into the background


def test_touchup_describe_and_params_round_trip():
    t = TouchUp(smooth=0.4, hair_color="honey", hair_amount=0.6)
    assert t.describe() == "Touch-up: smooth skin 40%, honey blonde hair 60%"
    assert t.title() == "Skin + honey blonde hair"
    assert TouchUp(hair_color="auburn").title() == "Auburn hair" and TouchUp(smooth=0.2).title() == "Skin touch-up"
    assert TouchUp.from_params({"kind": "touchup", **t.to_params()}) == t


def test_hair_and_face_selection_from_labels():
    _photo, _frame, labels, _ = _portrait()
    hair = imaging.hair_from_labels(labels) > 0
    face = imaging.face_from_labels(labels) > 0
    assert hair[labels == HAIR].mean() > 0.95
    assert not hair[np.isin(labels, imaging.FACE_CATEGORIES)].any()        # room for volume, never the face
    assert face[labels == EYES].all() and face[labels == LIPS].all()
    assert not face[labels == HAIR].any()


def test_skin_seen_through_a_dark_fringe_keeps_its_color():
    """The parser labels forehead skin under a thin fringe as hair; recoloring must not tint that skin."""
    photo, frame, labels, _ = _portrait()
    x, y, s = frame
    crop = photo[y:y + s, x:x + s]
    labels = labels.copy()
    band = (labels == SKIN) & (np.arange(s)[:, None] < s * 0.3 + 12) & (np.arange(s)[:, None] >= s * 0.3)
    labels[band] = HAIR                                        # skin under the fringe, labeled as hair
    crop[band] = (180, 140, 120)                               # ...and in the hair's shadow
    eng = TouchUpEngine(photo, frame, labels)
    out = eng.render(TouchUp(hair_color="auburn", hair_amount=1.0))[y:y + s, x:x + s]
    inner = cv2.erode(band.astype(np.uint8), np.ones((3, 3), np.uint8)) > 0
    before = cv2.cvtColor(crop, cv2.COLOR_RGB2LAB)[inner].astype(float)
    after = cv2.cvtColor(out, cv2.COLOR_RGB2LAB)[inner].astype(float)
    assert np.abs(after - before).max(axis=1).mean() < 4
    hair = cv2.erode((labels == HAIR).astype(np.uint8), np.ones((9, 9), np.uint8)) > 0
    hair &= np.arange(s)[:, None] < s * 0.25
    assert cv2.cvtColor(out, cv2.COLOR_RGB2LAB)[hair][:, 1].astype(float).mean() > \
        cv2.cvtColor(crop, cv2.COLOR_RGB2LAB)[hair][:, 1].astype(float).mean() + 10   # real hair still recolored


def test_highlights_in_a_dense_fringe_are_recolored_like_the_hair():
    """Warm highlights on dark hair look like skin seen through it, pixel by pixel; among dark strands (inside
    the fringe, not at its tips) they are hair and must take the new color too."""
    photo, frame, labels, _ = _portrait()
    x, y, s = frame
    crop = photo[y:y + s, x:x + s]
    streaks = np.zeros((s, s), bool)
    for cx in range(int(s * 0.36), int(s * 0.64), 8):
        streaks[int(s * 0.3) - 22:int(s * 0.3) - 12, cx:cx + 2] = True
    streaks &= labels == HAIR
    crop[streaks] = (120, 80, 65)                                # warm brown sheen, close to skin in color
    out = TouchUpEngine(photo, frame, labels).render(TouchUp(hair_color="ash", hair_amount=1.0))[y:y + s, x:x + s]
    before = cv2.cvtColor(crop, cv2.COLOR_RGB2LAB).astype(float)
    after = cv2.cvtColor(out, cv2.COLOR_RGB2LAB).astype(float)
    shift = after[..., 0] - before[..., 0]
    hair = cv2.erode((labels == HAIR).astype(np.uint8), np.ones((7, 7), np.uint8)).astype(bool) & ~streaks
    assert shift[streaks].mean() > 0.6 * shift[hair].mean()
    assert np.abs(after[..., 1:] - 128)[streaks].mean() < 0.6 * np.abs(before[..., 1:] - 128)[streaks].mean()


def test_thin_tips_over_skin_do_not_become_a_bright_outline():
    """Fringe tips let the skin show through: lighter and warmer than the hair. Recolored as pure hair they would
    turn into a bright orange line along the forehead."""
    photo, frame, labels, _ = _portrait()
    x, y, s = frame
    crop = photo[y:y + s, x:x + s]
    hair = labels == HAIR
    to_skin = cv2.distanceTransform((labels != SKIN).astype(np.uint8), cv2.DIST_L2, 3)
    tips = hair & (to_skin <= 5) & (np.abs(np.arange(s) - s / 2) < s * 0.15)[None, :]
    crop[tips] = (125, 99, 85)                                  # half hair, half skin
    out = TouchUpEngine(photo, frame, labels).render(TouchUp(hair_color="honey", hair_amount=1.0))[y:y + s, x:x + s]
    after = cv2.cvtColor(out, cv2.COLOR_RGB2LAB).astype(float)
    after[..., 0] *= 100.0 / 255.0
    inner = cv2.erode(hair.astype(np.uint8), np.ones((15, 15), np.uint8)).astype(bool)
    skin = cv2.erode((labels == SKIN).astype(np.uint8), np.ones((15, 15), np.uint8)).astype(bool)
    hair_l, skin_l, tips_l = (float(after[..., 0][m].mean()) for m in (inner, skin, tips))
    assert tips_l < (hair_l + skin_l) / 2 + 6                    # a blend of the new hair and the skin, no brighter
    assert after[..., 1][tips].mean() < max(after[..., 1][inner].mean(), after[..., 1][skin].mean()) + 3


def test_shiny_forehead_below_the_hair_is_not_hair():
    """Bright skin with less color (a shiny forehead) right under a dark fringe keeps its look."""
    photo, frame, labels, _ = _portrait()
    x, y, s = frame
    crop = photo[y:y + s, x:x + s]
    rows = np.arange(s)[:, None]
    shine = (labels == SKIN) & (rows >= s * 0.3) & (rows < s * 0.3 + 8) & (np.abs(np.arange(s) - s / 2) < s * 0.1)
    crop[shine] = (238, 222, 214)
    out = TouchUpEngine(photo, frame, labels).render(TouchUp(hair_color="honey", hair_amount=1.0))[y:y + s, x:x + s]
    inner = cv2.erode(shine.astype(np.uint8), np.ones((3, 3), np.uint8)) > 0
    assert np.abs(out[inner].astype(int) - crop[inner].astype(int)).max() <= 3


def test_dark_outline_against_a_plain_backdrop_takes_the_new_color():
    """A sharpened photo has a dark rim around the hair on a white backdrop; a lighter color must not leave it
    behind as an outline."""
    photo, frame, labels, _ = _portrait()
    x, y, s = frame
    crop = photo[y:y + s, x:x + s]
    hair = (labels == HAIR).astype(np.uint8)
    rim = (cv2.dilate(hair, np.ones((3, 3), np.uint8)) > 0) & (labels == BACKGROUND)
    crop[rim] = (12, 10, 10)
    out = TouchUpEngine(photo, frame, labels).render(TouchUp(hair_color="honey", hair_amount=1.0))[y:y + s, x:x + s]
    L = cv2.cvtColor(out, cv2.COLOR_RGB2LAB)[..., 0].astype(float)
    inside = cv2.erode(hair, np.ones((9, 9), np.uint8)) > 0
    assert L[rim].mean() > L[inside].mean() - 12
    far = ~cv2.dilate(hair, np.ones((21, 21), np.uint8)).astype(bool)
    assert np.array_equal(out[far], crop[far])                   # the backdrop itself is untouched
