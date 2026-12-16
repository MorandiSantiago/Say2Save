BEGIN;

DROP INDEX idx_speaker_profiles_name_nocase;

ALTER TABLE speakers ADD COLUMN identity_manual INTEGER NOT NULL DEFAULT 0
    CHECK (identity_manual IN (0, 1));

ALTER TABLE transcriptions ADD COLUMN normalized_recording_id INTEGER
    REFERENCES recordings(id) ON DELETE SET NULL;
ALTER TABLE transcriptions ADD COLUMN diarization_recording_id INTEGER
    REFERENCES recordings(id) ON DELETE SET NULL;

CREATE INDEX idx_transcriptions_diarization_recording
    ON transcriptions(meeting_id, diarization_recording_id, id);

-- Before this migration, diarized speakers without a profile received generic names.
-- Preserve a customized historical label when its audio can also be established.
UPDATE speakers SET identity_manual = 1
WHERE profile_id IS NULL AND stable_key GLOB 'diarization:[0-9]*'
  AND substr(stable_key, 13) NOT GLOB '*[^0-9]*'
  AND display_name <> ('Speaker ' || (CAST(substr(stable_key, 13) AS INTEGER) + 1));

-- Jobs record the audio actually used. Without a unique, surviving source, leave it unknown.
WITH transcription_audio AS (
    SELECT json_extract(payload_json, '$.transcription_id') AS transcription_id,
           min(json_extract(result_json, '$.normalized_recording_id')) AS recording_id
    FROM jobs WHERE job_type = 'transcribe' AND status = 'completed'
      AND json_type(result_json, '$.normalized_recording_id') = 'integer'
    GROUP BY transcription_id
    HAVING count(DISTINCT json_extract(result_json, '$.normalized_recording_id')) = 1
)
UPDATE transcriptions SET normalized_recording_id = r.id
FROM transcription_audio a JOIN recordings r ON r.id = a.recording_id
WHERE transcriptions.id = a.transcription_id
  AND transcriptions.meeting_id = r.meeting_id AND r.role = 'normalized';

WITH diarization_runs AS (
    SELECT json_extract(payload_json, '$.transcription_id') AS transcription_id,
           json_extract(payload_json, '$.recording_id') AS recording_id
    FROM jobs WHERE job_type = 'diarize' AND status = 'completed'
      AND json_type(payload_json, '$.recording_id') = 'integer'
    UNION ALL
    SELECT json_extract(payload_json, '$.transcription_id'),
           json_extract(result_json, '$.normalized_recording_id')
    FROM jobs WHERE job_type = 'transcribe' AND status = 'completed'
      AND json_type(result_json, '$.normalized_recording_id') = 'integer'
      AND json_extract(result_json, '$.speaker_count') > 0
), diarization_audio AS (
    SELECT transcription_id, min(recording_id) AS recording_id FROM diarization_runs
    GROUP BY transcription_id HAVING count(DISTINCT recording_id) = 1
)
UPDATE transcriptions SET diarization_recording_id = r.id
FROM diarization_audio a JOIN recordings r ON r.id = a.recording_id
WHERE transcriptions.id = a.transcription_id AND transcriptions.meeting_id = r.meeting_id
  AND r.role = 'normalized'
  AND EXISTS (SELECT 1 FROM speaker_turns WHERE transcription_id = transcriptions.id);

COMMIT;
