"""Bounded caption parsing; source text remains data, never markup or code."""
import html
import json
import math
import re

MAX_CAPTION_BYTES = 8 * 1024**2
MAX_CUES = 40000


def caption_tracks(metadata):
    tracks = []
    if not isinstance(metadata, dict):
        return tracks
    original = str(metadata.get('language') or '').lower()
    for key, kind in (('subtitles', 'human'), ('automatic_captions', 'auto')):
        group = metadata.get(key) or {}
        if not isinstance(group, dict):
            continue
        for language, formats in group.items():
            if not isinstance(language, str) or not isinstance(formats, list):
                continue
            for track in formats:
                if not isinstance(track, dict) or track.get('ext') not in ('json3', 'vtt', 'srt'):
                    continue
                if not isinstance(track.get('url'), str):
                    continue
                base = language.lower().removesuffix('-orig')
                # Prefer English, then the source language, without guessing translation.
                rank = (kind != 'human', not base.startswith('en'), base != original,
                        not language.endswith('-orig'), ('json3', 'vtt', 'srt').index(track['ext']), language)
                tracks.append((rank, dict(track, language=language, kind=kind)))
    return [track for _, track in sorted(tracks, key=lambda item: item[0])][:8]


def clean_text(value):
    value = re.sub(r'<[^>]*>', '', str(value))
    return re.sub(r'\s+', ' ', html.unescape(value)).strip()


def parse_captions(payload, extension, rolling=False):
    if not payload or len(payload) > MAX_CAPTION_BYTES:
        raise ValueError('Empty or oversized caption file.')
    text = payload.decode('utf-8-sig', errors='strict').replace('\r\n', '\n').replace('\r', '\n')
    cues = []
    if extension == 'json3':
        data = json.loads(text)
        if not isinstance(data, dict) or not isinstance(data.get('events'), list):
            raise ValueError('Invalid JSON captions.')
        for event in data['events']:
            if not isinstance(event, dict):
                raise ValueError('Invalid caption event.')
            words = event.get('segs')
            if not words:
                continue
            if not isinstance(words, list) or any(not isinstance(part, dict) for part in words):
                raise ValueError('Invalid caption text segments.')
            value = clean_text(''.join(str(part.get('utf8', '')) for part in words))
            if not value:
                continue
            start, length = float(event.get('tStartMs', -1)), float(event.get('dDurationMs', 0))
            cues.append((start, start + length, value))
    else:
        if extension not in ('vtt', 'srt') or (extension == 'vtt' and not text.lstrip().startswith('WEBVTT')):
            raise ValueError('Unsupported or invalid caption format.')
        clock = r'(?:\d{2,}:)?\d{2}:\d{2}[.,]\d{3}'
        timing = re.compile(r'^(' + clock + r')\s+-->\s+(' + clock + r')(?:\s+.*)?$')

        def milliseconds(value):
            parts = value.replace(',', '.').split(':')
            return sum(float(part) * factor for part, factor in zip(reversed(parts), (1000, 60000, 3600000)))

        for block in re.split(r'\n\s*\n', text):
            lines = block.strip().splitlines()
            if not lines or lines[0].startswith(('WEBVTT', 'NOTE', 'STYLE', 'REGION')):
                continue
            at = next((index for index, line in enumerate(lines[:2]) if '-->' in line), None)
            if at is None:
                raise ValueError('Unrecognized caption block.')
            match = timing.fullmatch(lines[at].strip())
            if not match:
                raise ValueError('Invalid caption timecode.')
            value = clean_text(' '.join(lines[at + 1:]))
            if value:
                cues.append((milliseconds(match[1]), milliseconds(match[2]), value))
    if not cues or len(cues) > MAX_CUES:
        raise ValueError('Missing or excessive caption cues.')
    segments = []
    for start, end, value in sorted(cues):
        if not math.isfinite(start) or not math.isfinite(end) or start < 0 or end <= start or end > 90 * 60 * 1000 + 15000:
            raise ValueError('Invalid caption duration.')
        # Automatic captions often repeat a rolling prefix; retain only new words.
        if rolling and segments and start < segments[-1]['end_ms']:
            words, before = value.split(), segments[-1]['text'].split()
            for count in range(min(len(words), len(before)), 0, -1):
                if words[:count] == before[-count:]:
                    value = ' '.join(words[count:])
                    break
        if value:
            segments.append({'id': f'S{len(segments) + 1:04}', 'start_ms': round(start),
                             'end_ms': round(end), 'text': value, 'boundary_review': False})
    if not segments:
        raise ValueError('No usable caption text.')
    return segments


def caption_coverage(segments, duration):
    first = min(s['start_ms'] for s in segments) / 1000
    last = max(s['end_ms'] for s in segments) / 1000
    tolerance = max(2, min(15, (duration or 0) * .03))
    frontier, largest_gap = first, 0
    for segment in segments:
        start, end = segment['start_ms'] / 1000, segment['end_ms'] / 1000
        largest_gap = max(largest_gap, start - frontier)
        frontier = max(frontier, end)
    complete = bool(duration and first <= tolerance and duration - tolerance <= last <= duration + tolerance
                    and largest_gap <= max(30, duration * .15))
    return {'status': 'ready' if complete else 'partial', 'processed_seconds': last,
            'total_seconds': duration, 'first_cue_seconds': first, 'last_cue_seconds': last,
            'largest_uncaptioned_gap_seconds': largest_gap,
            'coverage': 'caption_bounds_match_source' if complete else 'caption_coverage_unverified',
            'coverage_note': ('Caption timing reaches the source bounds; accuracy and uncaptained gaps are not independently verified.'
                              if complete else 'Caption timing does not establish full-source coverage. Audio transcription is required.'),
            'accuracy': 'unreviewed_source_captions'}
