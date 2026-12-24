-- SS-024: exact source spans, versioned lexical/optional pgvector index.
CREATE TABLE policy_indexes (
 id uuid PRIMARY KEY DEFAULT gen_random_uuid(),version_id uuid NOT NULL REFERENCES policy_source_versions(id),
 parser_key text NOT NULL, embedding_revision text NOT NULL DEFAULT 'none',
 status text NOT NULL DEFAULT 'draft' CHECK(status IN ('draft','ready','withdrawn')),
 chunk_count integer NOT NULL CHECK(chunk_count BETWEEN 1 AND 10000),
 manifest_hash text NOT NULL CHECK(manifest_hash ~ '^[0-9a-f]{64}$'),
 created_at timestamptz NOT NULL DEFAULT now(), reviewed_at timestamptz, reviewed_by text,
 UNIQUE(version_id,parser_key,embedding_revision,manifest_hash), UNIQUE(id,version_id),
 CHECK(status='draft' OR (reviewed_at IS NOT NULL AND reviewed_by IS NOT NULL))
);
CREATE UNIQUE INDEX uq_policy_ready_index ON policy_indexes(version_id) WHERE status='ready';
CREATE TABLE policy_chunks (
 id uuid PRIMARY KEY DEFAULT gen_random_uuid(),index_id uuid NOT NULL,version_id uuid NOT NULL,
 ordinal integer NOT NULL CHECK(ordinal>=0), section_label text NOT NULL, page_label text,
 start_offset integer NOT NULL CHECK(start_offset>=0), end_offset integer NOT NULL CHECK(end_offset>start_offset),
 body text NOT NULL CHECK(char_length(body) BETWEEN 1 AND 1800),
 body_hash text NOT NULL CHECK(body_hash ~ '^[0-9a-f]{64}$'),
 search_terms tsvector GENERATED ALWAYS AS (to_tsvector('simple',section_label||' '||body)) STORED,
 FOREIGN KEY(index_id,version_id) REFERENCES policy_indexes(id,version_id),
 UNIQUE(index_id,ordinal), UNIQUE(id,index_id)
);
CREATE INDEX ix_policy_chunks_fts ON policy_chunks USING gin(search_terms);
CREATE INDEX ix_policy_chunks_version ON policy_chunks(version_id,index_id);
CREATE TRIGGER guard_policy_chunk_update BEFORE UPDATE ON policy_chunks FOR EACH ROW EXECUTE FUNCTION ss_policy_source_immutable();
-- Optional on installations without vector. Never silently fake semantic vectors.
DO $$
BEGIN
 IF EXISTS(SELECT 1 FROM pg_available_extensions WHERE name='vector') THEN
   CREATE EXTENSION IF NOT EXISTS vector;
   EXECUTE 'CREATE TABLE policy_chunk_vectors (
     chunk_id uuid PRIMARY KEY, index_id uuid NOT NULL, embedding vector(1536) NOT NULL,
     FOREIGN KEY(chunk_id,index_id) REFERENCES policy_chunks(id,index_id))';
   EXECUTE 'CREATE INDEX ix_policy_chunk_vectors_hnsw ON policy_chunk_vectors USING hnsw (embedding vector_cosine_ops)';
   EXECUTE 'CREATE TRIGGER guard_policy_vector_update BEFORE UPDATE ON policy_chunk_vectors FOR EACH ROW EXECUTE FUNCTION ss_policy_source_immutable()';
 END IF;
END $$;
