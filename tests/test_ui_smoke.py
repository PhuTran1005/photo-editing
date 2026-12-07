"""End-to-end happy path through the real window, headless, with the demo engine (checklist 03-10)."""

import hashlib
import time

import numpy as np
import pytest

pytest.importorskip("PySide6")


def wait(app, predicate, timeout=60):
    end = time.time() + timeout
    while time.time() < end:
        app.processEvents()
        if predicate():
            return True
        time.sleep(0.01)
    return False


def sha(path):
    return hashlib.sha256(open(path, "rb").read()).hexdigest()


@pytest.fixture
def window(qapp, lps_home, monkeypatch):
    from portrait_studio.config import SettingsStore
    from portrait_studio.context import AppContext
    from portrait_studio.ui.main_window import MainWindow

    settings = SettingsStore()
    settings.data.engine = "demo"
    settings.data.preflight = False
    settings.data.exclude_from_backup = False
    settings.save()
    ctx = AppContext(settings)
    win = MainWindow(ctx)
    win.show()
    qapp.processEvents()
    yield win
    ctx.engine.shutdown()
    win.close()


def test_full_workflow(qapp, window, portrait_file, tmp_path, monkeypatch):
    from portrait_studio.ui import dialogs, main_window
    from portrait_studio.ui.dialogs import ExportDialog, ImportDialog

    ctx = window.ctx
    original_hash = sha(portrait_file)
    monkeypatch.setattr(ImportDialog, "exec", lambda self: ImportDialog.Accepted)
    window.import_photo(str(portrait_file))
    s = ctx.session
    assert s is not None and s.persist and s.dir.exists()
    assert window.stack.currentWidget() is window.editor

    ed = window.editor
    ok, reason, kind = ed._can_generate()
    assert not ok and kind == "mask"                       # Generate is gated on a mask (checklist 04)
    assert not ed.inspector.generate_btn.isEnabled()

    ed.smart_select("background")
    assert ed._coverage > 0
    ed.inspector.prompt.setPlainText("   ")
    assert ed._can_generate()[2] == "prompt"               # whitespace-only prompt rejected
    ed.inspector.prompt.setPlainText("a plain light grey studio backdrop")
    assert ed.inspector.generate_btn.isEnabled()

    # Undo/redo of the smart selection
    before = s.mask.copy()
    ed.undo.undo()
    assert ed._coverage == 0
    ed.undo.redo()
    assert np.array_equal(s.mask, before)

    ed.generate()
    assert ed.busy and not ed.canvas._editable              # inputs locked while running (checklist 06)
    assert wait(qapp, lambda: not ed.busy, 60)
    assert len(s.edits) == 1                                 # new version, original kept (checklist 07)
    v = s.edits[0]
    assert s.active_id == v.id and ed.canvas.compare()
    out = s.image(v.id)
    x, y, size = s.frame
    outside = np.ones(out.shape[:2], bool)
    outside[y:y + size, x:x + size] = False
    assert np.array_equal(out[outside], s.source.working[outside])
    s.flush()
    assert (s.dir / v.file).exists()

    # Switching back to the original never mutates it (checklist 08)
    ed.select_version("v0")
    assert np.array_equal(s.image("v0"), s.source.working)
    ed.undo.undo()
    assert s.active_id == v.id

    # Export (checklist 09)
    dest = tmp_path / "exports"
    dest.mkdir()
    dlg = ExportDialog(window, ctx, s, s.active_id)
    dlg.folder = str(dest)
    dlg._export()
    assert dlg.result is not None, dlg.error.text.text()
    exported = dest / (dlg.filename.text() + ".png")
    assert exported.exists()
    from portrait_studio.session import ExportRecord
    s.record_export(ExportRecord(dlg.result["path"], time.time(), s.active_id, 512, "png", dlg.result["bytes"], True))
    # Exporting into the session workspace is refused
    dlg2 = ExportDialog(window, ctx, s, s.active_id)
    dlg2.folder = str(s.dir)
    dlg2._export()
    assert dlg2.result is None

    # Cleanup never deletes original or export (checklist 10)
    monkeypatch.setattr(dialogs.ConfirmDialog, "ask", classmethod(lambda cls, *a, **k: True))
    monkeypatch.setattr(main_window.ConfirmDialog, "ask", classmethod(lambda cls, *a, **k: True))
    monkeypatch.setattr(main_window.ResultsDialog, "exec", lambda self: 0)
    folder = s.dir
    window.clear_current_session()
    assert ctx.session is None
    assert not (folder / "variants").exists()
    assert exported.exists()
    assert sha(portrait_file) == original_hash


def test_cancel_keeps_state(qapp, window, portrait_file, monkeypatch):
    from portrait_studio.ui.dialogs import ImportDialog

    monkeypatch.setattr(ImportDialog, "exec", lambda self: ImportDialog.Accepted)
    window.ctx.engine  # noqa: B018
    window.import_photo(str(portrait_file))
    ed = window.editor
    s = window.ctx.session
    ed.smart_select("background")
    mask = s.mask.copy()
    ed.inspector.prompt.setPlainText("white backdrop")
    ed.inspector.quality.set_value("best")
    ed.generate()
    assert wait(qapp, lambda: window.ctx.engine.state == "busy", 20)
    ed.cancel_generation()
    assert wait(qapp, lambda: not ed.busy, 20)
    assert s.edits == [] and np.array_equal(s.mask, mask)
    assert ed.inspector.prompt.toPlainText() == "white backdrop"


def test_pages_render(qapp, window):
    for key in ("home", "privacy", "settings", "editor"):
        window.navigate(key)
        qapp.processEvents()
        img = window.grab()
        assert not img.isNull()


def test_qt_binding_has_no_refcount_bug(qapp):
    """PySide6 6.12.0 drops a None reference per void call; on Python <= 3.11 that aborts the app."""
    from portrait_studio.app import binding_refcount_bug

    assert not binding_refcount_bug()


def test_long_painting_session_is_stable(qapp, window, portrait_file, monkeypatch):
    """Thousands of repaints (spinner, canvas) must not exhaust any refcount."""
    from portrait_studio.ui.dialogs import ImportDialog

    monkeypatch.setattr(ImportDialog, "exec", lambda self: ImportDialog.Accepted)
    window.import_photo(str(portrait_file))
    canvas = window.editor.canvas
    spinner = window.editor.inspector.spinner
    spinner.show()
    for _ in range(1500):
        canvas.repaint()
        spinner.repaint()
    assert True


def _start(window, portrait_file, monkeypatch):
    from portrait_studio.ui.dialogs import ImportDialog

    monkeypatch.setattr(ImportDialog, "exec", lambda self: ImportDialog.Accepted)
    window.import_photo(str(portrait_file))
    ed = window.editor
    ed.smart_select("background")
    ed.inspector.prompt.setPlainText("plain grey backdrop")
    return ed, window.ctx.session


def test_menu_actions_recover_after_generation(qapp, window, portrait_file, monkeypatch):
    ed, s = _start(window, portrait_file, monkeypatch)
    ed.generate()
    assert not window.actions["generate"].isEnabled() and window.actions["cancel"].isEnabled()
    assert not window.actions["undo"].isEnabled()                 # no undo while generating
    assert wait(qapp, lambda: not ed.busy, 60)
    assert window.actions["generate"].isEnabled() and window.actions["export"].isEnabled()
    assert window.actions["import"].isEnabled() and not window.actions["cancel"].isEnabled()


def test_undo_is_ignored_while_generating(qapp, window, portrait_file, monkeypatch):
    ed, s = _start(window, portrait_file, monkeypatch)
    mask = s.mask.copy()
    ed.inspector.quality.set_value("best")
    ed.generate()
    ed.do_undo()
    assert np.array_equal(s.mask, mask)
    ed.cancel_generation()
    assert wait(qapp, lambda: not ed.busy, 30)


def test_canvas_matches_active_version_with_several_results(qapp, window, portrait_file, monkeypatch):
    ed, s = _start(window, portrait_file, monkeypatch)
    ed.inspector.count.set_value("3")
    ed.generate()
    assert wait(qapp, lambda: len(s.edits) >= 1, 60)
    ed.select_version("v0")                                         # user looks at the original meanwhile
    assert wait(qapp, lambda: not ed.busy, 60)
    assert len(s.edits) == 3
    assert s.active_id == "v0"
    assert ed.canvas._image is s.image(s.active_id)


def test_variation_reruns_from_the_same_base(qapp, window, portrait_file, monkeypatch):
    ed, s = _start(window, portrait_file, monkeypatch)
    ed.generate()
    assert wait(qapp, lambda: not ed.busy, 60)
    first = s.active
    ed.generate(variation=True)
    assert wait(qapp, lambda: not ed.busy, 60)
    second = s.edits[-1]
    assert second.base == first.base == "v0" and second.seed != first.seed


def test_turning_off_prompt_storage_rewrites_session_record(qapp, window, portrait_file, monkeypatch):
    ed, s = _start(window, portrait_file, monkeypatch)
    ed.generate()
    assert wait(qapp, lambda: not ed.busy, 60)
    s.flush()
    assert "plain grey backdrop" in (s.dir / "session.json").read_text()
    window.ctx.update_settings(store_prompts=False)
    s.flush()
    assert "plain grey backdrop" not in (s.dir / "session.json").read_text()


def test_export_refuses_to_overwrite_original(qapp, window, portrait_file, monkeypatch):
    from portrait_studio.ui.dialogs import ExportDialog

    ed, s = _start(window, portrait_file, monkeypatch)
    dlg = ExportDialog(window, window.ctx, s, "v0")
    dlg.folder = str(portrait_file.parent)
    dlg.filename.setText(portrait_file.stem)
    dlg.format.setCurrentIndex(dlg.format.findData("jpeg"))
    before = sha(portrait_file)
    dlg._export()
    assert dlg.result is None and sha(portrait_file) == before


def test_open_with_waits_for_open_dialog(qapp, window, monkeypatch):
    """A photo opened from Finder while a dialog is up must not swap the session underneath it."""
    from PySide6.QtGui import QFileOpenEvent
    from PySide6.QtWidgets import QApplication, QWidget

    from portrait_studio.app import _FileOpenFilter

    calls = []
    monkeypatch.setattr(window, "import_photo", lambda path=None: calls.append(path))
    filt = _FileOpenFilter(window)
    modal = QWidget()
    monkeypatch.setattr(QApplication, "activeModalWidget", staticmethod(lambda: modal))
    assert filt.eventFilter(qapp, QFileOpenEvent("/tmp/x.jpg"))
    assert calls == [] and filt.pending == "/tmp/x.jpg"
    monkeypatch.setattr(QApplication, "activeModalWidget", staticmethod(lambda: None))
    assert wait(qapp, lambda: calls, 5)
    assert calls == ["/tmp/x.jpg"] and filt.pending is None


def test_setup_assistant_downloads_and_activates_model(qapp, window, hub, monkeypatch):
    """Non-developer path: Setup Assistant → Download → helper process → verified model → ready."""
    from portrait_studio.ui.setup_assistant import SetupAssistant

    monkeypatch.setenv("LPS_MODEL_SOURCE", hub)
    ctx = window.ctx
    ctx.update_settings(engine="diffusion")
    dlg = SetupAssistant(window, ctx, "model")
    dlg.show()
    assert dlg.stack.currentIndex() == dlg.MODEL and dlg.options.isVisible()
    dlg.opt_download.radio.setChecked(True)
    dlg._primary()
    assert wait(qapp, lambda: dlg.stack.currentIndex() == dlg.DONE or dlg.progress_error.isVisible(), 60)
    assert dlg.stack.currentIndex() == dlg.DONE, dlg.progress_error.text.text()
    assert ctx.model is not None and ctx.model.ok and ctx.model.installed_by == "Setup Assistant"
    assert (ctx.settings.models_dir / "stable-diffusion-inpainting" / "lps_manifest.json").exists()
    assert ctx.parser is not None and ctx.parser.name == "face-parsing"     # portrait analysis came along
    dlg.accept()
    assert ctx.settings.data.onboarded


def test_setup_assistant_demo_choice(qapp, window):
    from portrait_studio.ui.setup_assistant import SetupAssistant

    ctx = window.ctx
    ctx.update_settings(engine="diffusion")
    dlg = SetupAssistant(window, ctx, "welcome")
    dlg.show()
    dlg._primary()                       # welcome -> model
    dlg.opt_demo.radio.setChecked(True)
    dlg._primary()
    assert ctx.demo and ctx.settings.data.onboarded


def test_invert_of_empty_selection_does_nothing(qapp, window, portrait_file, monkeypatch):
    from portrait_studio.ui.dialogs import ImportDialog

    monkeypatch.setattr(ImportDialog, "exec", lambda self: ImportDialog.Accepted)
    window.import_photo(str(portrait_file))
    ed = window.editor
    ed.invert_mask()
    assert not window.ctx.session.mask.any()
    assert "face" in ed.hint.text()


def test_face_overlap_warning_offers_protection(qapp, window, portrait_file, monkeypatch):
    from portrait_studio.ui import editor as editor_mod
    from portrait_studio.ui.dialogs import ImportDialog

    monkeypatch.setattr(ImportDialog, "exec", lambda self: ImportDialog.Accepted)
    window.import_photo(str(portrait_file))
    ed = window.editor
    s = window.ctx.session
    s.face = (300, 300, 300, 360)                    # pretend a face was detected
    x, y, size = s.frame
    s.mask[y:y + size, x:x + size] = 255
    ed._mask_changed()
    ed.inspector.prompt.setPlainText("professional headshot")
    ed.inspector.protect_face.setEnabled(True)
    ed.inspector.protect_face.setChecked(False)
    asked = []
    monkeypatch.setattr(editor_mod.ChoiceDialog, "ask",
                        classmethod(lambda cls, *a, **k: asked.append(a[2]) or "protect"))
    ed.generate()
    assert asked and "face" in asked[0]
    assert ed.inspector.protect_face.isChecked()
    assert wait(qapp, lambda: not ed.busy, 60)


def test_inspector_fits_without_clipping(qapp, window, portrait_file, monkeypatch):
    """Long labels must wrap or move to tooltips: the inspector never gets wider than its panel."""
    from PySide6.QtWidgets import QScrollArea

    from portrait_studio.ui.dialogs import ImportDialog

    monkeypatch.setattr(ImportDialog, "exec", lambda self: ImportDialog.Accepted)
    window.import_photo(str(portrait_file))
    ins = window.editor.inspector
    ins.protect_hair.show()
    ins.face_note.show()
    ins._toggle_advanced(True)
    scroll = ins.findChild(QScrollArea)
    for mode in ("ai", "touchup"):
        ins.set_mode(mode)
        for size in ((1120, 720), (1440, 900)):
            window.resize(*size)
            for _ in range(5):
                qapp.processEvents()
            need = scroll.widget().minimumSizeHint().width()
            assert need <= scroll.viewport().width(), (mode, size, need, scroll.viewport().width())


def _fake_analysis(window):
    """Portrait-analysis labels for the current frame (the demo setup has no parsing model)."""
    from pathlib import Path

    from portrait_studio.imaging import BACKGROUND, EYES, HAIR, LIPS, NECK, SKIN

    ed = window.editor
    s = window.ctx.session
    x, y, size = s.frame
    yy, xx = np.mgrid[0:size, 0:size]
    labels = np.full((size, size), BACKGROUND, np.uint8)
    labels[((xx - size / 2) / (size * 0.2)) ** 2 + ((yy - size * 0.42) / (size * 0.26)) ** 2 < 1] = SKIN
    labels[(yy > size * 0.66) & (yy < size * 0.8) & (np.abs(xx - size / 2) < size * 0.08)] = NECK
    labels[(((xx - size / 2) / (size * 0.24)) ** 2 + ((yy - size * 0.3) / (size * 0.2)) ** 2 < 1)
           & (yy < size * 0.24)] = HAIR
    labels[(np.abs(np.abs(xx - size / 2) - size * 0.07) < size * 0.025) & (np.abs(yy - size * 0.38) < 6)] = EYES
    labels[(np.abs(xx - size / 2) < size * 0.05) & (np.abs(yy - size * 0.55) < 5)] = LIPS
    window.ctx.parser = Path("fake-face-parsing")
    ed._parse_cache[ed._parse_key()] = labels
    return labels


def test_touchup_previews_then_applies_a_new_version(qapp, window, portrait_file, monkeypatch):
    from portrait_studio.ui.dialogs import ImportDialog

    monkeypatch.setattr(ImportDialog, "exec", lambda self: ImportDialog.Accepted)
    window.import_photo(str(portrait_file))
    ed, ins, s = window.editor, window.editor.inspector, window.ctx.session
    _fake_analysis(window)
    original = s.image("v0").copy()
    ins.mode.buttons["touchup"].click()
    assert ed.mode == "touchup" and ins.touch_page.isVisible() and not ins.ai_page.isVisible()
    assert ins.skin_section.isEnabled() and ins.hair_section.isEnabled()
    assert not ins.apply_touch_btn.isEnabled()
    ins.touch_sliders["smooth"].setValue(60)
    ins.hair_buttons["auburn"].click()
    assert wait(qapp, lambda: ed._touch_preview is not None, 10)
    assert ins.apply_touch_btn.isEnabled() and len(s.edits) == 0          # a preview is not a version
    ins.apply_touch_btn.click()
    assert len(s.edits) == 1 and s.active.params["kind"] == "touchup"
    assert s.active.title == "Skin + auburn hair"
    assert s.active.params["hair_color"] == "auburn" and s.active.params["smooth"] == 0.6
    assert np.array_equal(s.image("v0"), original)                     # the original is never modified
    assert not np.array_equal(s.image(s.active_id), original)
    assert ins.touch_sliders["smooth"].value() == 0 and ed._touch_preview is None
    assert "Touch-up" in ins.details_prompt.text() and not ins.reuse_btn.isEnabled()
    ins.touch_sliders["brighten"].setValue(40)
    assert wait(qapp, lambda: ed._touch_preview is not None, 10)
    ins.reset_touch_btn.click()
    assert ed._touch_preview is None and ins.touch_sliders["brighten"].value() == 0
    ins.mode.buttons["ai"].click()
    assert ed.mode == "ai" and ins.ai_page.isVisible() and ed.canvas.tool() == "brush"


def test_touchup_without_portrait_analysis_explains_why(qapp, window, portrait_file, monkeypatch):
    from portrait_studio.ui.dialogs import ImportDialog

    monkeypatch.setattr(ImportDialog, "exec", lambda self: ImportDialog.Accepted)
    window.import_photo(str(portrait_file))
    window.ctx.parser = None
    ins = window.editor.inspector
    ins.mode.buttons["touchup"].click()
    assert ins.touch_status.isVisible() and "portrait-analysis" in ins.touch_status.text.text()
    assert ins.touch_setup_btn.isVisible() and not ins.skin_section.isEnabled()


def test_smart_select_hair_and_face_set_protection(qapp, window, portrait_file, monkeypatch):
    from portrait_studio.imaging import HAIR, SKIN
    from portrait_studio.ui.dialogs import ImportDialog

    monkeypatch.setattr(ImportDialog, "exec", lambda self: ImportDialog.Accepted)
    window.import_photo(str(portrait_file))
    ed, ins, s = window.editor, window.editor.inspector, window.ctx.session
    labels = _fake_analysis(window)
    ed.update_state()
    x, y, size = s.frame
    ins.smart_hair.click()
    sel = s.mask[y:y + size, x:x + size] >= 128
    assert sel[labels == HAIR].mean() > 0.9 and not sel[labels == SKIN].any()
    assert ins.protect_face.isChecked() and not ins.protect_hair.isChecked()
    assert ins.ideas_group == "hair"
    ins.smart_face.click()
    sel = s.mask[y:y + size, x:x + size] >= 128
    assert sel[labels == SKIN].mean() > 0.9 and not sel[labels == HAIR].any()
    assert not ins.protect_face.isChecked() and ins.strength.value() == "light"
    assert ins.ideas_group == "face"
    ins.prompt.setPlainText("subtle natural makeup")
    assert "Light change" in ins.face_note.text()
    ins.smart_clothing.click()
    assert ins.protect_face.isChecked() and ins.protect_hair.isChecked()


def test_light_face_edit_skips_the_warning(qapp, window, portrait_file, monkeypatch):
    from portrait_studio.ui import editor as editor_mod
    from portrait_studio.ui.dialogs import ImportDialog

    monkeypatch.setattr(ImportDialog, "exec", lambda self: ImportDialog.Accepted)
    window.import_photo(str(portrait_file))
    ed, ins = window.editor, window.editor.inspector
    _fake_analysis(window)
    ed.update_state()
    ins.smart_face.click()
    ins.prompt.setPlainText("subtle natural makeup")
    asked = []
    monkeypatch.setattr(editor_mod.ChoiceDialog, "ask", classmethod(lambda cls, *a, **k: asked.append(a) or "cancel"))
    ed.generate()
    assert not asked and ed.busy                                      # Light change: no likeness warning
    assert ed._job["params"]["strength"] == 0.35
    assert wait(qapp, lambda: not ed.busy, 60)


def test_face_protection_turns_on_when_analysis_finds_a_missed_face(qapp, window, portrait_file, monkeypatch):
    """The basic detector can miss a face against a bright white backdrop. When the portrait analysis finds it,
    protection turns on, unless the user already chose."""
    from portrait_studio.ui.dialogs import ImportDialog

    monkeypatch.setattr(ImportDialog, "exec", lambda self: ImportDialog.Accepted)
    window.import_photo(str(portrait_file))
    ed, ins, s = window.editor, window.editor.inspector, window.ctx.session
    s.face = None
    ed.load_session()
    assert not ins.protect_face.isChecked()
    labels = _fake_analysis(window)
    ed._parse_cache.clear()
    ed._parse_pending["r1"] = (ed._parse_key(), s.frame[2])
    ed._on_parsed({"request_id": "r1", "labels": labels})
    assert ins.protect_face.isChecked() and ins.protect_face.isEnabled()
    ins.protect_face.click()                                         # the user turns it off on purpose
    ed._parse_cache.clear()
    ed._parse_pending["r2"] = (ed._parse_key(), s.frame[2])
    ed._on_parsed({"request_id": "r2", "labels": labels})
    assert not ins.protect_face.isChecked()
