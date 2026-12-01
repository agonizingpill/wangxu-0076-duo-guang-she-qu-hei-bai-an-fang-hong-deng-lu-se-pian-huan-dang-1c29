-- Model versions, per-paper blind tests and the production dispatch ledger.
CREATE TABLE model_versions(
    id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    paper_class text NOT NULL CHECK(paper_class IN ('graded_fb','vc_rc')),
    label text NOT NULL,
    method text NOT NULL CHECK(method IN ('principal_component','direct_dose')),
    status text NOT NULL DEFAULT 'draft' CHECK(status IN ('draft','enabled','retired')),
    enabled_at timestamptz,
    created_by text NOT NULL REFERENCES users(username),
    created_at timestamptz NOT NULL DEFAULT now(),
    UNIQUE(paper_class,label)
);
CREATE UNIQUE INDEX model_versions_one_enabled ON model_versions(paper_class) WHERE status='enabled';

CREATE TABLE blind_tests(
    code text PRIMARY KEY,
    paper_class text NOT NULL CHECK(paper_class IN ('graded_fb','vc_rc')),
    baseline_version bigint NOT NULL REFERENCES model_versions(id),
    candidate_version bigint NOT NULL REFERENCES model_versions(id),
    training_sample_refs text[] NOT NULL,
    training_sha256 text NOT NULL,
    status text NOT NULL DEFAULT 'open' CHECK(status IN ('open','awaiting_results','revealed','voided')),
    opened_by text NOT NULL REFERENCES users(username),
    opened_at timestamptz NOT NULL DEFAULT now(),
    revealed_at timestamptz,
    voided_reason text,
    CHECK(baseline_version<>candidate_version)
);

CREATE TABLE blind_test_strips(
    id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    test text NOT NULL REFERENCES blind_tests(code),
    position int NOT NULL,
    sample_ref text NOT NULL UNIQUE,
    paper_class text NOT NULL CHECK(paper_class IN ('graded_fb','vc_rc')),
    blue numeric(9,4) NOT NULL CHECK(blue>=0),
    green numeric(9,4) NOT NULL CHECK(green>=0),
    red numeric(9,4) NOT NULL CHECK(red>=0),
    minutes numeric(6,2) NOT NULL CHECK(minutes>0),
    measured_fog numeric(8,5),
    UNIQUE(test,position)
);
CREATE TABLE blind_test_predictions(
    test text NOT NULL REFERENCES blind_tests(code),
    model_version bigint NOT NULL REFERENCES model_versions(id),
    predictions jsonb NOT NULL,
    training_sha256 text NOT NULL,
    submitted_by text NOT NULL REFERENCES users(username),
    submitted_at timestamptz NOT NULL DEFAULT now(),
    PRIMARY KEY(test,model_version)
);
CREATE TABLE blind_test_results(
    test text PRIMARY KEY REFERENCES blind_tests(code),
    baseline_missed int NOT NULL,
    baseline_false_alarms int NOT NULL,
    candidate_missed int NOT NULL,
    candidate_false_alarms int NOT NULL,
    activated boolean NOT NULL,
    decided_by text NOT NULL REFERENCES users(username),
    decided_at timestamptz NOT NULL DEFAULT now()
);

CREATE TABLE prediction_dispatches(
    job_id bigint PRIMARY KEY REFERENCES jobs(id),
    paper_class text NOT NULL CHECK(paper_class IN ('graded_fb','vc_rc')),
    model_version bigint NOT NULL REFERENCES model_versions(id),
    dispatched_at timestamptz NOT NULL DEFAULT now()
);

ALTER TABLE model_versions ADD COLUMN enabled_by_test text REFERENCES blind_tests(code);
