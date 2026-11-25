"""The Pillow face used by the desktop window."""
from backseat.face import SS, H, W, Face, FaceState, path_points


def test_path_parser_handles_absolute_relative_and_curves():
    pts = path_points("M168 330 h64 v70 c-10 26 -54 26 -64 0 z")
    assert pts[0] == (168, 330) and pts[1] == (232, 330) and pts[2] == (232, 400)
    assert pts[-1] == (168, 330)  # closed back to the start
    q = path_points("M0 0 Q10 10 20 0", steps=2)
    assert q == [(0, 0), (10, 5), (20, 0)]


def test_frame_is_transparent_around_the_face():
    face = Face(FaceState())
    img, _ = face.frame()
    assert img.size == (W * SS, H * SS)
    assert img.getpixel((2, 2))[3] == 0  # corner: fully transparent
    assert img.getpixel((200 * SS, 250 * SS))[3] == 255  # middle of the face: solid


def test_mouth_opens_with_loudness_and_eyes_close_in_a_blink():
    state = FaceState(loudness=lambda: 1.0)
    face = Face(state)
    for _ in range(10):
        img, _ = face.frame()
    assert face.open > .9
    face.blink_start = __import__("time").monotonic() - 0.08  # inside the closed part of a blink
    shut, _ = face.frame()
    assert shut.getpixel((150 * SS, 232 * SS))[:3] != (255, 255, 255)  # no white of the eye showing


def test_caption_wraps_long_text():
    face = Face(FaceState(caption="word " * 40))
    box = face.caption_box(600)
    assert box is not None and box.width <= 600 and box.height > 100


def test_blush_is_blended_not_see_through():
    face = Face(FaceState(expression="excited"))
    img, _ = face.frame()
    r, g, b, a = img.getpixel((136 * SS, 268 * SS))
    assert a == 255 and r > 240 and g > 150  # pink on skin, fully opaque
