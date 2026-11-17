-- Optional hosted processor storage. Apply once after reviewing this project's
-- storage policies. This does not import old artifacts or enable public access.
BEGIN;
INSERT INTO storage.buckets (id, name, public, file_size_limit, allowed_mime_types)
VALUES ('casai-processor', 'casai-processor', false, 32000000,
        ARRAY['application/octet-stream'])
ON CONFLICT (id) DO NOTHING;

DO $guard$
BEGIN
  IF NOT EXISTS (SELECT 1 FROM storage.buckets
    WHERE id='casai-processor' AND name='casai-processor' AND public=false
      AND file_size_limit=32000000
      AND allowed_mime_types=ARRAY['application/octet-stream']::text[])
  THEN RAISE EXCEPTION 'Existing processor bucket configuration differs; review manually';
  END IF;
END;
$guard$;

-- Restrictive policy also prevents an unrelated permissive policy from granting
-- browser users access to this bucket. The trusted server role bypasses RLS.
-- No new browser-readable/uploadable object policies are installed.
CREATE POLICY casai_processor_backend_only ON storage.objects
  AS RESTRICTIVE FOR ALL TO anon, authenticated
  USING (bucket_id <> 'casai-processor')
  WITH CHECK (bucket_id <> 'casai-processor');
COMMIT;
