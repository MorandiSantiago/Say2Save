BEGIN IMMEDIATE;

CREATE INDEX IF NOT EXISTS idx_transcript_segments_speaker
ON transcript_segments(speaker_id);

DROP TRIGGER IF EXISTS transcript_segments_search_insert;
DROP TRIGGER IF EXISTS transcript_segments_search_update;
DROP TRIGGER IF EXISTS transcript_segments_search_delete;
DROP TRIGGER IF EXISTS speakers_search_name_update;

-- Reuse segment IDs as FTS rowids so trigger updates avoid scanning the index.
DELETE FROM transcript_search;
INSERT INTO transcript_search(rowid, meeting_id, segment_id, speaker_name, text)
SELECT s.id, t.meeting_id, s.id, COALESCE(p.display_name, ''), s.text
FROM transcript_segments s
JOIN transcriptions t ON t.id = s.transcription_id
LEFT JOIN speakers p ON p.id = s.speaker_id;

CREATE TRIGGER transcript_segments_search_insert
AFTER INSERT ON transcript_segments
BEGIN
    INSERT INTO transcript_search(rowid, meeting_id, segment_id, speaker_name, text)
    SELECT NEW.id, t.meeting_id, NEW.id, COALESCE(p.display_name, ''), NEW.text
    FROM transcriptions t
    LEFT JOIN speakers p ON p.id = NEW.speaker_id
    WHERE t.id = NEW.transcription_id;
END;

CREATE TRIGGER transcript_segments_search_update
AFTER UPDATE OF text, speaker_id ON transcript_segments
WHEN OLD.text IS NOT NEW.text OR OLD.speaker_id IS NOT NEW.speaker_id
BEGIN
    UPDATE transcript_search
    SET text = NEW.text,
        speaker_name = COALESCE((SELECT display_name FROM speakers WHERE id = NEW.speaker_id), '')
    WHERE rowid = NEW.id;
END;

CREATE TRIGGER transcript_segments_search_delete
AFTER DELETE ON transcript_segments
BEGIN
    DELETE FROM transcript_search WHERE rowid = OLD.id;
END;

CREATE TRIGGER speakers_search_name_update
AFTER UPDATE OF display_name ON speakers
WHEN OLD.display_name IS NOT NEW.display_name
BEGIN
    UPDATE transcript_search
    SET speaker_name = NEW.display_name
    WHERE rowid IN (SELECT id FROM transcript_segments WHERE speaker_id = NEW.id);
END;

COMMIT;
