"""Multilingual and GPU speech settings for Adopt's video worker.

The defaults (English, CPU) are covered by test_adopt_video; these exercise
WB_VIDEO_LANGUAGE=auto with a multilingual model, and WB_VIDEO_WHISPER_GPU.
"""
import json
import unittest
from unittest.mock import patch

import adopt_video as video
from test_adopt_video import VideoTests


class MultilingualTests(VideoTests):
    def store_with(self, model_name, language):
        job_id = self.job()
        directory = self.store.directory(job_id)
        model = directory / model_name
        model.write_bytes(b'fixture model')
        self.store.whisper_model = model
        self.store.speech_language = language if not model_name.endswith('.en.bin') else 'en'
        audio = directory / 'audio.wav'
        audio.write_bytes(b'fixture audio')
        outputs = {}
        self.store.record(outputs, 'audio', audio)
        video.atomic_json(directory / 'ffprobe.json', {'format': {'duration': '20'}})
        return job_id, directory, model, audio, outputs

    def run_whisper(self, directory, base_text, language_detected):
        """Fake ffmpeg + whisper-cli: write the raw JSON whisper would."""
        calls = []

        def fake_run(argv, *a, **k):
            calls.append(argv)
            if argv[0] == 'whisper-cli':
                out = argv[argv.index('-of') + 1] + '.json'
                video.atomic_json(video.Path(out), {
                    'result': {'language': language_detected},
                    'transcription': [{'offsets': {'from': 0, 'to': 9000}, 'text': base_text}]})
            return ''
        return calls, fake_run

    def test_auto_language_passes_auto_and_records_detected_language(self):
        job_id, directory, model, audio, outputs = self.store_with('ggml-large-v3-turbo-q5_0.bin', 'auto')
        calls, fake_run = self.run_whisper(directory, 'Exporta un informe privado.', 'es')
        row = self.store._row(job_id)
        row['outputs'] = outputs
        with patch.object(video.shutil, 'which', return_value='/fixture/whisper-cli'), \
                patch.object(self.store, 'run', side_effect=fake_run):
            result = self.store._transcribe(row)
        whisper = next(c for c in calls if c[0] == 'whisper-cli')
        self.assertEqual(whisper[whisper.index('-l') + 1], 'auto')
        self.assertEqual(result['_transcript']['language'], 'es')
        self.assertEqual(result['_transcript']['status'], 'ready')

    def test_english_only_model_stays_english_even_if_auto_requested(self):
        job_id, directory, model, audio, outputs = self.store_with('ggml-base.en.bin', 'auto')
        self.assertEqual(self.store.speech_language, 'en')
        calls, fake_run = self.run_whisper(directory, 'Export a private report.', 'en')
        row = self.store._row(job_id)
        row['outputs'] = outputs
        with patch.object(video.shutil, 'which', return_value='/fixture/whisper-cli'), \
                patch.object(self.store, 'run', side_effect=fake_run):
            result = self.store._transcribe(row)
        whisper = next(c for c in calls if c[0] == 'whisper-cli')
        self.assertEqual(whisper[whisper.index('-l') + 1], 'en')
        self.assertEqual(result['_transcript']['language'], 'en')

    def test_gpu_setting_drops_no_gpu_flag_and_marks_recipe(self):
        job_id, directory, model, audio, outputs = self.store_with('ggml-large-v3-turbo-q5_0.bin', 'auto')
        calls, fake_run = self.run_whisper(directory, 'Bonjour.', 'fr')
        row = self.store._row(job_id)
        row['outputs'] = outputs
        with patch.object(video, 'SPEECH_GPU', True), \
                patch.object(video.shutil, 'which', return_value='/fixture/whisper-cli'), \
                patch.object(self.store, 'run', side_effect=fake_run):
            self.store._transcribe(row)
        whisper = next(c for c in calls if c[0] == 'whisper-cli')
        self.assertNotIn('-ng', whisper)
        self.assertEqual(whisper[whisper.index('-t') + 1], '8')
        run = json.loads((directory / 'transcription-run.json').read_text())
        self.assertTrue(run.get('gpu'))

    def test_preflight_reports_language_and_model(self):
        self.store_with('ggml-large-v3-turbo-q5_0.bin', 'auto')
        p = self.store.preflight()
        self.assertEqual(p['language'], 'Auto-detected language')
        self.assertEqual(p['speech_model'], 'ggml-large-v3-turbo-q5_0.bin')


def load_tests(loader, tests, pattern):
    # Run only the tests defined in this module (the base class runs in its own file).
    suite = unittest.TestSuite()
    for name in loader.getTestCaseNames(MultilingualTests):
        if name in MultilingualTests.__dict__:
            suite.addTest(MultilingualTests(name))
    return suite


if __name__ == '__main__':
    unittest.main()
