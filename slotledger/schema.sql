CREATE EXTENSION IF NOT EXISTS btree_gist;

CREATE TABLE IF NOT EXISTS booking (
  tenant uuid NOT NULL, id uuid NOT NULL,
  state text NOT NULL CHECK (state IN ('held','confirmed','expired','cancelled')),
  resources text[] NOT NULL CHECK (cardinality(resources) > 0),
  starts timestamptz NOT NULL, ends timestamptz NOT NULL,
  expires timestamptz NOT NULL,
  PRIMARY KEY (tenant,id), CHECK (starts < ends)
);
CREATE INDEX IF NOT EXISTS due_holds ON booking (tenant,expires) WHERE state='held';

-- Only live claims have rows. A booking can require several resources.
CREATE TABLE IF NOT EXISTS claim (
  tenant uuid NOT NULL, id uuid NOT NULL, resource text NOT NULL,
  period tstzrange NOT NULL CHECK (NOT isempty(period)),
  PRIMARY KEY (tenant,id,resource),
  FOREIGN KEY (tenant,id) REFERENCES booking(tenant,id),
  EXCLUDE USING gist (tenant WITH =, resource WITH =, period WITH &&)
);

CREATE TABLE IF NOT EXISTS receipt (
  tenant uuid NOT NULL, request_id uuid NOT NULL, command jsonb NOT NULL,
  status integer NOT NULL, response jsonb NOT NULL,
  PRIMARY KEY (tenant,request_id)
);

CREATE TABLE IF NOT EXISTS history (
  sequence bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
  tenant uuid NOT NULL, id uuid NOT NULL, event text NOT NULL,
  recorded timestamptz NOT NULL DEFAULT clock_timestamp(),
  snapshot jsonb NOT NULL,
  FOREIGN KEY (tenant,id) REFERENCES booking(tenant,id)
);
CREATE INDEX IF NOT EXISTS history_tenant ON history (tenant,sequence);
