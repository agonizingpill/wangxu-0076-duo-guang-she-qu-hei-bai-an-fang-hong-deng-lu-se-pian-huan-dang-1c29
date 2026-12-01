"""Register fog model versions and resolve the one enabled per paper class."""
from core.errors import DomainError


def create(conn,form,actor):
    if conn.execute("SELECT 1 FROM model_versions WHERE paper_class=%s AND label=%s",
                    (form.paper_class,form.label)).fetchone():
        raise DomainError(409,"A fog model with this label already exists for the paper class")
    return conn.execute(
        """
        INSERT INTO model_versions(paper_class,label,method,created_by)
        VALUES(%s,%s,%s,%s) RETURNING *
        """,(form.paper_class,form.label,form.method,actor),
    ).fetchone()


def enabled(conn,paper_class,lock=False):
    query="SELECT * FROM model_versions WHERE paper_class=%s AND status='enabled'"
    if lock:
        query+=" FOR UPDATE"
    return conn.execute(query,(paper_class,)).fetchone()


def require_enabled(conn,paper_class):
    record=enabled(conn,paper_class)
    if not record:
        raise DomainError(409,"No enabled fog model exists for this paper class")
    return record


def listing(conn,paper_class=None):
    if paper_class:
        return conn.execute("SELECT * FROM model_versions WHERE paper_class=%s ORDER BY id",
                           (paper_class,)).fetchall()
    return conn.execute("SELECT * FROM model_versions ORDER BY paper_class,id").fetchall()
