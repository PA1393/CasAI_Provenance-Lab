// Isolated PostgreSQL policy rehearsal; never connects to Supabase or researcher data.
import assert from "node:assert/strict";
import { readFile } from "node:fs/promises";
import { PGlite } from "@electric-sql/pglite";

const sql = await readFile(new URL("../apps/api/migrations/010_private_processor_storage.sql", import.meta.url), "utf8");
async function database(publicConflict = false) {
  const db = new PGlite();
  await db.exec(`CREATE ROLE anon; CREATE ROLE authenticated; CREATE ROLE service_role BYPASSRLS;
    CREATE SCHEMA storage;
    CREATE TABLE storage.buckets (id text PRIMARY KEY,name text,public boolean,file_size_limit bigint,allowed_mime_types text[]);
    CREATE TABLE storage.objects (bucket_id text,name text);
    ALTER TABLE storage.objects ENABLE ROW LEVEL SECURITY;
    GRANT USAGE ON SCHEMA storage TO anon,authenticated,service_role;
    GRANT ALL ON storage.objects TO anon,authenticated,service_role;
    CREATE POLICY unrelated_permissive_policy ON storage.objects FOR ALL TO anon,authenticated USING (true) WITH CHECK (true);
    INSERT INTO storage.objects VALUES ('casai-processor','synthetic-private'),('other-bucket','unrelated');`);
  if (publicConflict) await db.exec("INSERT INTO storage.buckets VALUES ('casai-processor','casai-processor',true,32000000,ARRAY['application/octet-stream']);");
  return db;
}
const db = await database();
try {
  await db.exec(sql);
  assert.equal((await db.query<{public:boolean}>("SELECT public FROM storage.buckets WHERE id='casai-processor'")).rows[0].public,false);
  for (const role of ["anon","authenticated"]) {
    await db.exec(`SET ROLE ${role};`);
    assert.deepEqual((await db.query("SELECT name FROM storage.objects")).rows,[{name:"unrelated"}]);
    await assert.rejects(()=>db.exec("INSERT INTO storage.objects VALUES ('casai-processor','forbidden')"),/row-level security/);
    assert.equal((await db.query("UPDATE storage.objects SET name='changed' WHERE bucket_id='casai-processor' RETURNING name")).rows.length,0);
    assert.equal((await db.query("DELETE FROM storage.objects WHERE bucket_id='casai-processor' RETURNING name")).rows.length,0);
    await db.exec("RESET ROLE;");
  }
  await db.exec("SET ROLE service_role;");
  assert.equal((await db.query("SELECT * FROM storage.objects WHERE bucket_id='casai-processor'")).rows.length,1);
  await db.exec("RESET ROLE;");
} finally { await db.close(); }
const conflict = await database(true);
try {
  await assert.rejects(()=>conflict.exec(sql),/configuration differs/);
  await conflict.exec("ROLLBACK;");
  assert.equal((await conflict.query<{public:boolean}>("SELECT public FROM storage.buckets WHERE id='casai-processor'")).rows[0].public,true);
} finally { await conflict.close(); }
console.log("PASS: private bucket, restrictive browser read/write denial despite permissive policies, unrelated bucket unchanged, backend access, and conflicting configuration abort. In-memory rehearsal only.");
