# Scoutly: Step-by-Step FastAPI + LangGraph + Postgres + Alembic Guide

This guide walks you through building the complete backend for **Scoutly**—a B2C AI Job Finder where candidates save their simple job preferences (CRUD) and trigger a **LangGraph AI Agent** that searches the web, scores job listings against their profile, and saves the best matches to PostgreSQL.

---

## Architecture & Folder Structure

Before writing code, here is how all the files connect together:

```text
scoutly-backend/
├── .env                    # Secret keys & Postgres connection string
├── requirements.txt        # Python dependencies
├── alembic.ini             # Alembic migration config
├── alembic/
│   ├── env.py              # Connects Alembic to our models.py & db.py
│   └── versions/           # Auto-generated SQL migration files
└── app/
    ├── __init__.py
    ├── db.py               # Database engine, session factory, and Base class
    ├── models.py           # SQLAlchemy ORM tables (Candidate, JobMatch)
    ├── schemas.py          # Pydantic v2 models for API validation
    ├── graph.py            # LangGraph AI Agent (Query -> Search -> Score -> Retry loop)
    ├── services.py         # Business logic connecting CRUD & LangGraph
    └── main.py             # FastAPI routes tying everything together
```

---

## Step 1: Project Setup & `.env`

Create your project folder, set up a virtual environment, and install the dependencies.

### `requirements.txt`

```txt
fastapi==0.115.6
uvicorn[standard]==0.34.0
sqlalchemy==2.0.36
psycopg2-binary==2.9.10
alembic==1.14.0
pydantic[email]==2.10.4
pydantic-settings==2.7.0
python-dotenv==1.0.1
langgraph==0.2.60
langchain-google-genai==2.0.8
tavily-python==0.5.0
```

Install everything:

```bash
python -m venv venv
source venv/bin/activate   # On Windows: venv\Scripts\activate
pip install -r requirements.txt
```

### `.env`

Create a `.env` file in the root directory. (You can spin up Postgres locally via Docker: `docker run --name scoutly-pg -e POSTGRES_PASSWORD=postgres -e POSTGRES_DB=scoutly -p 5432:5432 -d postgres:16`.)

```ini
# PostgreSQL connection string
DATABASE_URL=postgresql+psycopg2://postgres:postgres@localhost:5432/scoutly

# LLM API Key (Google Gemini)
GOOGLE_API_KEY=your_gemini_api_key_here

# Web Search API Key for the Job Agent (Tavily has a generous free tier)
TAVILY_API_KEY=your_tavily_api_key_here
```

**What we are doing here:**
We are keeping secrets and environment-specific settings out of our Python code. `DATABASE_URL` tells SQLAlchemy and Alembic where Postgres lives, `GOOGLE_API_KEY` powers our LLM reasoning in LangGraph, and `TAVILY_API_KEY` lets our agent search real, live job postings on the internet.

---

## Step 2: Database Connection (`app/db.py`)

This file establishes the connection pool to PostgreSQL and provides a reusable database session for every FastAPI request.

### What Is SQLAlchemy?

**SQLAlchemy** is Python's standard **database toolkit and ORM (Object-Relational Mapper)**.

Without an ORM, you have to open raw connections, write raw SQL strings (`SELECT * FROM candidates WHERE id = %s`), and manually convert tuple results into Python dicts. With SQLAlchemy, you define **Python classes** (`Candidate`, `JobMatch`) and work with normal **Python objects**—and SQLAlchemy translates your code into safe, parameterized SQL behind the scenes (which also prevents SQL injection).

---

### What Every Piece in `app/db.py` Does

1. **`DATABASE_URL`**
   - `"postgresql+psycopg2://postgres:postgres@localhost:5432/scoutly"`
   - Tells SQLAlchemy **3 things**: which database (`postgresql`), which low-level driver to talk to it (`psycopg2`), and where it lives (`user:password@host:port/database_name`).

2. **`create_engine(...)` → `engine`**
   - Builds the **connection pool** to PostgreSQL. Opening a brand-new network connection on every HTTP request is slow, so `engine` keeps a pool of reusable connections ready.
   - `pool_pre_ping=True`: Tests if a pooled connection is still alive before using it (avoids crashes if Postgres restarted).
   - `echo=False`: Tip while learning—set this to `True` temporarily and SQLAlchemy will print every actual SQL query it runs to your terminal!

3. **`sessionmaker(...)` → `SessionLocal`**
   - Creates a **factory** (not a session yet). Every time you call `SessionLocal()`, it produces one fresh `Session` workspace for one HTTP request.
   - `bind=engine`: Hooks those sessions up to our Postgres `engine`.
   - `autocommit=False`: Nothing is permanently saved until you explicitly call `db.commit()` (giving you safe, all-or-nothing transactions).
   - `autoflush=False`: Stops SQLAlchemy from silently pushing pending changes to Postgres mid-query before you intend to.

4. **`DeclarativeBase` → `class Base(DeclarativeBase)`**
   - The **parent class** all your models inherit from (`class Candidate(Base):`, `class JobMatch(Base):`).
   - Behind the scenes, `Base` maintains a registry called **`Base.metadata`** that automatically catalogs every table, column, and constraint defined on its subclasses. That's why Alembic only needs `target_metadata = Base.metadata` to discover your entire schema!

5. **`get_db()`**
   - A FastAPI dependency generator (`Depends(get_db)`).
   - Opens a fresh session (`SessionLocal()`), hands it to your route (`yield db`), and—**even if the route throws an exception**—the `finally:` block guarantees `db.close()` runs so the connection is returned to the pool instead of leaking.

---

### Quick Mental Model

```text
create_engine()   -> The water main & connection pool to PostgreSQL
sessionmaker()    -> A faucet that pours 1 fresh cup (Session) per request
DeclarativeBase   -> The blueprint registry that tracks all your tables (Base.metadata)
get_db()          -> Pours the cup before a request and cleans it up in `finally:`
```

> **Tip:** Keep `.env` in the **project root** (next to `alembic.ini` and `requirements.txt`), not inside `app/`, so `load_dotenv()` finds it automatically when running `uvicorn app.main:app`.

### `app/db.py`

```python
import os
from dotenv import load_dotenv
from sqlalchemy import create_engine
from sqlalchemy.orm import DeclarativeBase, sessionmaker

load_dotenv()

DATABASE_URL = os.getenv(
    "DATABASE_URL",
    "postgresql+psycopg2://postgres:postgres@localhost:5432/scoutly",
)

# The Engine manages the connection pool to PostgreSQL
engine = create_engine(
    DATABASE_URL,
    pool_pre_ping=True,  # Verifies connections are alive before using them
    echo=False,          # Set to True if you want to see raw SQL queries in terminal
)

# SessionLocal is a factory that creates a fresh DB session per HTTP request
SessionLocal = sessionmaker(autocommit=False, autoflush=False, bind=engine)


# Modern SQLAlchemy 2.0 Base class that all ORM models inherit from
class Base(DeclarativeBase):
    pass


# FastAPI Dependency: yields a DB session and guarantees it closes after the request
def get_db():
    db = SessionLocal()
    try:
        yield db
    finally:
        db.close()
```

**What we are doing here:**
- `engine` is the core interface to PostgreSQL. `pool_pre_ping=True` prevents stale-connection crashes if Postgres restarts.
- `SessionLocal` creates isolated transactions for each API call.
- `get_db()` is a Python generator used with FastAPI's `Depends(get_db)`. Even if an endpoint throws an error, the `finally` block ensures the database connection is safely returned to the pool.

---

## Step 3: Database Tables (`app/models.py`)

### What Is SQLAlchemy?

**SQLAlchemy** is Python's bridge between **Python classes/objects** and **SQL databases** (like PostgreSQL).

Under the hood, it has **two layers**—which is why your imports come from `sqlalchemy`, `sqlalchemy.dialects.postgresql`, and `sqlalchemy.orm`:
- **SQLAlchemy Core (`sqlalchemy`):** Defines SQL types, tables, constraints, and database-specific features.
- **SQLAlchemy ORM (`sqlalchemy.orm`):** Maps those SQL tables onto Python classes (`Candidate`, `JobMatch`) so you can work with normal Python objects.

---

### What Each of Those 3 Import Lines Does

#### 1. Standard SQL Column Types & Constraints
```python
from sqlalchemy import DateTime, ForeignKey, Integer, String, Text
```
These are universal SQL building blocks (they work on Postgres, MySQL, SQLite, etc.):
- **`Integer`** → Whole numbers (`INTEGER` in SQL), e.g., `id`, `match_score`.
- **`String`** → Bounded text (`VARCHAR(n)` in SQL, like `String(120)` → `VARCHAR(120)`), e.g., `full_name`, `email`, `status`.
- **`Text`** → Unlimited-length text (`TEXT` in SQL), e.g., `apply_url`, `why_it_fits`, `extra_preferences`.
- **`DateTime`** → Date + time (`TIMESTAMP WITH TIME ZONE` when `timezone=True`), e.g., `created_at`, `updated_at`.
- **`ForeignKey`** → Links a column in one table to a primary key in another table (`ForeignKey("candidates.id")`), ensuring every `JobMatch` belongs to a real `Candidate`.

---

#### 2. PostgreSQL-Specific Feature ("Dialect")
```python
from sqlalchemy.dialects.postgresql import ARRAY
```
- Not every SQL database has the same extra features—SQLAlchemy groups database-specific types under `sqlalchemy.dialects.<db_name>`.
- **`ARRAY`** is a **PostgreSQL-native array type** (`VARCHAR[]`). It lets you store `skills = ["Python", "FastAPI", "PostgreSQL"]` directly as a real array column in Postgres instead of a messy comma-separated string.

---

#### 3. SQLAlchemy 2.0 ORM Mapping Tools
```python
from sqlalchemy.orm import Mapped, mapped_column, relationship
```
These connect your **Python class attributes** to **PostgreSQL columns and related tables**:
- **`Mapped`** → Tells Python, your IDE, and SQLAlchemy the **Python type** of an attribute (e.g., `Mapped[int]`, `Mapped[Optional[str]]`, `Mapped[List[str]]`).
- **`mapped_column`** → Configures the **database column** rules (SQL type, `primary_key=True`, `unique=True`, `nullable=False`, `default=...`).
- **`relationship`** → Creates a **Python-level shortcut** between two models (`candidate.job_matches` ↔ `job.candidate`) built on top of `ForeignKey`, so you don't have to write manual SQL `JOIN`s. *(It does not create a column in Postgres.)*

---

### Seeing All 3 Lines Work Together in One Field

```python
skills: Mapped[List[str]] = mapped_column(ARRAY(String), default=list, nullable=False)
#       ▲                   ▲             ▲     ▲
#       │                   │             │     └── Core SQL type (from sqlalchemy)
#       │                   │             └──────── Postgres dialect type (from sqlalchemy.dialects.postgresql)
#       │                   └────────────────────── ORM column definition (from sqlalchemy.orm)
#       └────────────────────────────────────────── ORM Python type hint (from sqlalchemy.orm)
```

We only need two clean, relational tables:
1. `candidates`: Stores the candidate's basic details and job preferences.
2. `job_matches`: Stores the jobs discovered by the LangGraph agent (linked to a candidate), along with their match score, AI reasoning, and application status.

Here is a clear breakdown of each database + SQLAlchemy concept using your `Candidate` and `JobMatch` tables from `app/models.py`:

---

### 1. Primary Key (`primary_key=True`)
A **Primary Key** is the unique ID for every row in a table.
- It **cannot be duplicated** and **cannot be `NULL`**.
- Example: Even if two users are both named `"Rohan Mehta"`, `Candidate.id` (`1` vs `2`) lets PostgreSQL tell them apart unambiguously.

---

### 2. Index (`index=True`)
An **Index** works just like the **index at the back of a book**.
- **Without an index:** When you run `WHERE email = 'rohan@example.com'`, Postgres checks rows 1, 2, 3... all the way to the end (*full table scan*).
- **With an index:** Postgres uses a fast lookup structure (B-Tree) to jump straight to the matching row in milliseconds.
- **Where to put it:** On columns you filter or join by frequently (`Candidate.email` for login, `JobMatch.candidate_id` for fetching a user's jobs).
- *(Bonus tip: Postgres automatically creates an index on `primary_key=True` and `unique=True` columns, so `index=True` on `id` is technically optional—just a common SQLAlchemy habit.)*

---

### 3. Foreign Key (`ForeignKey(...)`) — and Why It's Not on `Candidate`
A **Foreign Key** is a column in one table that points to the **Primary Key** of another table.
- You noticed there's no `ForeignKey` inside `Candidate`—that's intentional! In a **One-to-Many** relationship, the `ForeignKey` **always lives on the "Many" side** (`JobMatch`):

```text
candidates (ONE side)                 job_matches (MANY side)
┌────┬─────────────┐                  ┌────┬──────────────┬─────────────────┐
│ id │ full_name   │◄────────────────┐│ id │ candidate_id │ title           │
├────┼─────────────┤                 ├┼────┼──────────────┼─────────────────┤
│ 1  │ Rohan Mehta │                 ││ 10 │ 1  (FK)      │ FastAPI Dev     │
│ 2  │ Priya Shah  │                 └│ 11 │ 1  (FK)      │ Python Backend  │
└────┴─────────────┘                  └────┴──────────────┴─────────────────┘
```

- `candidate_id: Mapped[int] = mapped_column(ForeignKey("candidates.id", ondelete="CASCADE"))` guarantees two things at the PostgreSQL level:
  1. **Referential integrity:** You can't insert a `JobMatch` with `candidate_id = 999` if Candidate `999` doesn't exist.
  2. **`ondelete="CASCADE"`:** If Candidate `1` is deleted, Postgres automatically deletes all `job_matches` where `candidate_id = 1`.

---

### 4. Explaining the `relationship(...)` Line by Line

```python
# One-to-Many relationship: Deleting a candidate deletes their job matches
job_matches: Mapped[List["JobMatch"]] = relationship(
    "JobMatch", back_populates="candidate", cascade="all, delete-orphan"
)
```

> **Key mental model:** `relationship(...)` does **NOT** create a column in PostgreSQL! It is a **Python / SQLAlchemy convenience** built on top of `JobMatch.candidate_id` (`ForeignKey`) so you can write `candidate.job_matches` in Python instead of writing manual SQL `JOIN`s.

- **`Mapped[List["JobMatch"]]`**: Tells Python & SQLAlchemy that `candidate.job_matches` returns a Python `list` of `JobMatch` objects. `"JobMatch"` is in quotes because `class JobMatch` is defined further down in the file.
- **`"JobMatch"`**: The target ORM model class name.
- **`back_populates="candidate"`**: Connects both sides (`Candidate.job_matches` ↔ `JobMatch.candidate`). If you append a job to `candidate.job_matches`, `job.candidate` is automatically populated in memory too.
- **`cascade="all, delete-orphan"`**:
  - `all`: Operations like `db.delete(candidate)` cascade to its child `JobMatch` objects in SQLAlchemy.
  - `delete-orphan`: If you remove a `JobMatch` from `candidate.job_matches` in Python (leaving it without a parent `Candidate`), SQLAlchemy automatically deletes that row from the DB.

---

### 5. One-to-Many vs. One-to-One Relationships

| Relationship | Meaning (Example) | How it's modeled in DB | How it looks in SQLAlchemy |
| :--- | :--- | :--- | :--- |
| **One-to-Many (1 : N)** | **1** `Candidate` has **many** `JobMatch`es; each `JobMatch` belongs to **1** `Candidate`. | `ForeignKey("candidates.id")` on the **Many** table (`job_matches`). | `Candidate.job_matches: Mapped[List["JobMatch"]]` (a **list**). |
| **One-to-One (1 : 1)** | **1** `Candidate` has **at most 1** `Resume` (and that `Resume` belongs to only that `Candidate`). | `ForeignKey("candidates.id")` **+ `unique=True`** on the child table (`resumes`) so no two rows can point to the same candidate. | `Candidate.resume: Mapped[Optional["Resume"]]` (a **single object**, not a list). |

Example of a **One-to-One** in SQLAlchemy 2.0 (if you ever added a `Resume` table):

```python
# Inside Candidate:
resume: Mapped[Optional["Resume"]] = relationship(
    "Resume", back_populates="candidate", uselist=False, cascade="all, delete-orphan"
)

# Inside Resume:
candidate_id: Mapped[int] = mapped_column(
    ForeignKey("candidates.id", ondelete="CASCADE"), unique=True, nullable=False
)
```

Notice the two differences for 1-to-1: **`unique=True`** on the foreign key, and a **single object** (not `List[...]`) on the `relationship`.

### Forward References & Fetching Related Rows

---

#### 1. Why Is `"JobMatch"` Written as a String (in Quotes)?

Python reads `app/models.py` **top to bottom**.

In `app/models.py`:
- `class Candidate(Base):` is defined **first** (lines at the top).
- `class JobMatch(Base):` is defined **below** it.

When Python is reading `class Candidate`, `JobMatch` **does not exist in memory yet**. If you wrote `Mapped[List[JobMatch]]` or `relationship(JobMatch, ...)` without quotes, Python would immediately crash with:
```text
NameError: name 'JobMatch' is not defined
```

Putting `"JobMatch"` in quotes is called a **forward reference**:
- It tells Python & SQLAlchemy: *"Don't look up `JobMatch` right now—wait until the whole file finishes loading, then resolve `"JobMatch"` from `Base`'s registry."*
- Because `Candidate` and `JobMatch` point to **each other**, at least one side *must* use quotes—so SQLAlchemy developers simply quote the class name on both sides (`"JobMatch"` and `"Candidate"`).

---

#### 2. How Do You Actually Fetch a Candidate's `JobMatch` Rows?

First, clear up one common point of confusion:
- There is **no `job_matches` column** inside PostgreSQL's `candidates` table.
- PostgreSQL has **two separate tables** (`candidates` and `job_matches`), linked by the foreign key `job_matches.candidate_id`.
- `Candidate.job_matches = relationship(...)` is a **Python shortcut** that automatically queries `job_matches` for you behind the scenes.

Here is how you call it in **Python (SQLAlchemy)** and in **raw PostgreSQL**:

---

#### A. In Python (SQLAlchemy) — Two Ways

**Way 1: Using the `relationship` attribute (`candidate.job_matches`)**
```python
from sqlalchemy import select

# 1. Load Candidate #1
candidate = db.get(Candidate, 1)

# 2. Access their job matches like a normal Python list!
jobs = candidate.job_matches  # -> [JobMatch(...), JobMatch(...)]

for job in jobs:
    print(job.title, job.company, job.match_score)
```
The moment you access `candidate.job_matches`, SQLAlchemy automatically runs `SELECT * FROM job_matches WHERE candidate_id = 1` in PostgreSQL and returns a Python list of `JobMatch` objects.

And thanks to `back_populates="candidate"`, it works **in reverse** too:
```python
job = db.get(JobMatch, 10)
owner = job.candidate  # -> Candidate(id=1, full_name="Rohan Mehta", ...)
```

**Way 2: Querying `JobMatch` directly (what `services.py` does)**
```python
jobs = db.scalars(
    select(JobMatch)
    .where(JobMatch.candidate_id == 1)
    .order_by(JobMatch.match_score.desc())
).all()
```
- **When to use Way 1:** When you already have a `candidate` object and just want all their matches (or want `db.delete(candidate)` to cascade-delete their matches).
- **When to use Way 2:** When you want PostgreSQL to **filter** (e.g., `status == "applied"`), **sort** (`match_score.desc()`), or **paginate** (`offset`/`limit`)—which is why `list_candidate_jobs()` in `services.py` queries `JobMatch` directly.

---

#### B. In Raw PostgreSQL (`psql` / pgAdmin)

If you query PostgreSQL directly without Python:

```sql
-- Option 1: Get all job matches for candidate #1
SELECT *
FROM job_matches
WHERE candidate_id = 1
ORDER BY match_score DESC;

-- Option 2: Pull candidate details + job matches together with a JOIN
SELECT c.full_name, j.title, j.company, j.match_score, j.status
FROM candidates c
JOIN job_matches j ON j.candidate_id = c.id
WHERE c.id = 1;
```

### `app/models.py`

```python
from datetime import datetime, timezone
from typing import List, Optional

from sqlalchemy import DateTime, ForeignKey, Integer, String, Text
from sqlalchemy.dialects.postgresql import ARRAY
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.db import Base


class Candidate(Base):
    __tablename__ = "candidates"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, index=True)
    full_name: Mapped[str] = mapped_column(String(120), nullable=False)
    email: Mapped[str] = mapped_column(String(255), unique=True, index=True, nullable=False)

    # Core job preferences
    target_role: Mapped[str] = mapped_column(String(150), nullable=False)
    experience_level: Mapped[str] = mapped_column(String(60), default="Mid-Level")
    work_mode: Mapped[str] = mapped_column(String(40), default="Remote")  # Remote, Hybrid, On-site, Any
    preferred_location: Mapped[Optional[str]] = mapped_column(String(120), nullable=True)
    expected_salary: Mapped[Optional[str]] = mapped_column(String(80), nullable=True)

    # Postgres native ARRAY column for storing skill tags cleanly
    skills: Mapped[List[str]] = mapped_column(ARRAY(String), default=list, nullable=False)
    extra_preferences: Mapped[Optional[str]] = mapped_column(Text, nullable=True)

    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=lambda: datetime.now(timezone.utc)
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        default=lambda: datetime.now(timezone.utc),
        onupdate=lambda: datetime.now(timezone.utc),
    )

    # One-to-Many relationship: Deleting a candidate deletes their job matches
    job_matches: Mapped[List["JobMatch"]] = relationship(
        "JobMatch", back_populates="candidate", cascade="all, delete-orphan"
    )


class JobMatch(Base):
    __tablename__ = "job_matches"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, index=True)
    candidate_id: Mapped[int] = mapped_column(
        ForeignKey("candidates.id", ondelete="CASCADE"), nullable=False, index=True
    )

    title: Mapped[str] = mapped_column(String(200), nullable=False)
    company: Mapped[str] = mapped_column(String(150), nullable=False)
    location: Mapped[str] = mapped_column(String(150), default="Flexible")
    work_mode: Mapped[str] = mapped_column(String(50), default="Unknown")
    salary: Mapped[Optional[str]] = mapped_column(String(100), nullable=True)
    apply_url: Mapped[str] = mapped_column(Text, nullable=False)

    # AI Agent enrichment fields
    match_score: Mapped[int] = mapped_column(Integer, nullable=False)
    why_it_fits: Mapped[str] = mapped_column(Text, nullable=False)
    matched_skills: Mapped[List[str]] = mapped_column(ARRAY(String), default=list, nullable=False)

    # User tracking status (CRUD): discovered | saved | applied | interviewing | dismissed
    status: Mapped[str] = mapped_column(String(40), default="discovered", nullable=False)

    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=lambda: datetime.now(timezone.utc)
    )

    candidate: Mapped["Candidate"] = relationship("Candidate", back_populates="job_matches")
```

**What we are doing here:**
- We use **SQLAlchemy 2.0 typed `Mapped[...]` syntax**, which gives you full IDE autocomplete and static type safety.
- We use PostgreSQL's native `ARRAY(String)` type for `skills` and `matched_skills` instead of hacky comma-separated strings.
- `cascade="all, delete-orphan"` ensures referential integrity: if a candidate deletes their account, Postgres automatically cleans up all their associated `job_matches`.

---

## Step 4: Database Migrations with Alembic

Think of **Alembic as `git` for your PostgreSQL database schema**.

On **Day 1** (empty database), running `Base.metadata.create_all(engine)` or pasting `CREATE TABLE` directly in pgAdmin feels simpler. The real pain starts on **Day 2**—when your database already has real data and your `models.py` changes.

---

### Concrete Example: Imagine Scoutly Has 500 Users Saved
Now you add one new column to `Candidate` in `app/models.py` (say, `hashed_password` or `github_url`).

| Approach | What Happens? |
| :--- | :--- |
| **`Base.metadata.create_all(engine)`** | **Does nothing!** `create_all()` only creates tables that don't exist yet—it **cannot** add/rename columns, change column lengths, or add constraints to existing tables. To update the table, you'd have to `DROP` it and **wipe all 500 users' data**. |
| **Manual SQL in pgAdmin (`ALTER TABLE ...`)** | Works once on your laptop, but: <br>1. Your code (`models.py`) and DB drift out of sync across dev, staging, production, and teammates' machines.<br>2. No version history of *what* changed or *when*.<br>3. No safe automatic undo if a change breaks production. |
| **Alembic** | 1. Compares `models.py` against Postgres and generates a versioned migration script (`upgrade()` + `downgrade()`) in `alembic/versions/`.<br>2. Runs `ALTER TABLE` **without deleting existing data** and tracks the current version in Postgres's `alembic_version` table.<br>3. Any teammate or production server just runs `alembic upgrade head` to reach the exact same schema automatically.<br>4. If a release breaks, `alembic downgrade -1` cleanly reverses the schema change. |

---

### Bottom Line
- For a throwaway 1-hour script where wiping the DB is fine → `Base.metadata.create_all()` is okay.
- For **any real FastAPI backend** (or portfolio/production project) where tables evolve over time without losing user data → **Alembic is essential**, and interviewers expect you to know it.

Never use `Base.metadata.create_all()` in production—it cannot alter existing tables. Instead, we use **Alembic** to track schema changes as versioned migrations.

### 1. Initialize Alembic

```bash
alembic init alembic
```

### 2. Wire `alembic/env.py` to our `db.py` and `models.py`

Open `alembic/env.py`, find `target_metadata = None`, and update the top section like this:

```python
import os
import sys
from dotenv import load_dotenv

# Add project root to Python path so Alembic can import `app`
sys.path.append(os.path.dirname(os.path.dirname(__file__)))
load_dotenv()

from app.db import Base, DATABASE_URL
from app import models  # noqa: F401 - required so Alembic discovers all tables

config.set_main_option("sqlalchemy.url", DATABASE_URL)
target_metadata = Base.metadata
```

### 3. Generate and Apply Your First Migration

```bash
# Compares models.py against Postgres and writes a migration script
alembic revision --autogenerate -m "create candidates and job_matches tables"

# Executes the migration against Postgres
alembic upgrade head
```

**What we are doing here:**
Whenever you add a new column to `models.py` in the future (e.g., `github_url`), you just run `alembic revision --autogenerate` and `alembic upgrade head`. Alembic safely evolves your database without wiping existing user data.

---

## Step 5: Request & Response Schemas (`app/schemas.py`)

SQLAlchemy models represent **database tables**. Pydantic schemas represent **API JSON payloads**. Keeping them separate prevents leaking internal fields and gives FastAPI automatic request validation and Swagger docs.

### `app/schemas.py`

```python
from datetime import datetime
from typing import List, Literal, Optional
from pydantic import BaseModel, ConfigDict, EmailStr, Field, field_validator


# ==========================================
# Candidate Schemas
# ==========================================
class CandidateBase(BaseModel):
    full_name: str = Field(..., min_length=2, max_length=120)
    email: EmailStr
    target_role: str = Field(..., min_length=2, max_length=150)
    experience_level: str = Field(default="Mid-Level", max_length=60)
    work_mode: Literal["Remote", "Hybrid", "On-site", "Any"] = "Remote"
    preferred_location: Optional[str] = Field(default=None, max_length=120)
    expected_salary: Optional[str] = Field(default=None, max_length=80)
    skills: List[str] = Field(default_factory=list)
    extra_preferences: Optional[str] = None

    @field_validator("email", mode="after")
    @classmethod
    def normalize_email(cls, value: EmailStr) -> str:
        return str(value).strip().lower()


class CandidateCreate(CandidateBase):
    pass


class CandidateUpdate(BaseModel):
    """All fields optional for partial PATCH updates."""
    full_name: Optional[str] = Field(default=None, min_length=2, max_length=120)
    target_role: Optional[str] = Field(default=None, min_length=2, max_length=150)
    experience_level: Optional[str] = None
    work_mode: Optional[Literal["Remote", "Hybrid", "On-site", "Any"]] = None
    preferred_location: Optional[str] = None
    expected_salary: Optional[str] = None
    skills: Optional[List[str]] = None
    extra_preferences: Optional[str] = None


class CandidateResponse(CandidateBase):
    id: int
    created_at: datetime
    updated_at: datetime

    # Allows Pydantic to read data directly from SQLAlchemy ORM objects
    model_config = ConfigDict(from_attributes=True)


# ==========================================
# Job Match Schemas
# ==========================================
JobStatus = Literal["discovered", "saved", "applied", "interviewing", "dismissed"]


class JobMatchResponse(BaseModel):
    id: int
    candidate_id: int
    title: str
    company: str
    location: str
    work_mode: str
    salary: Optional[str]
    apply_url: str
    match_score: int
    why_it_fits: str
    matched_skills: List[str]
    status: JobStatus
    created_at: datetime

    model_config = ConfigDict(from_attributes=True)


class JobMatchStatusUpdate(BaseModel):
    status: JobStatus


class AgentScoutResponse(BaseModel):
    candidate_id: int
    agent_summary: str
    attempts_used: int
    jobs_found: List[JobMatchResponse]
```

**What we are doing here:**
- `CandidateCreate` enforces required fields on `POST`.
- `CandidateUpdate` makes every field optional so users can update just their `target_role` or `skills` via `PATCH`.
- `Literal[...]` restricts `work_mode` and `status` to valid values—FastAPI will automatically return a `422 Unprocessable Entity` if someone sends garbage data.

---

## Step 6: The LangGraph AI Job Finder (`app/graph.py`)

This is the heart of the AI workflow. Instead of a single fragile prompt, we build a **stateful LangGraph pipeline with a conditional retry loop**:

1. **`plan_queries` node:** Reads the candidate profile and crafts targeted search queries. (If this is a retry, it broadens the queries.)
2. **`search_web` node:** Calls Tavily Search to pull live job postings from the web.
3. **`evaluate_and_rank` node:** Uses Gemini with **Structured Outputs** to parse the raw web results, score each job from 0–100 against the candidate's preferences, and write a concise `why_it_fits` explanation.
4. **Conditional Edge (`should_retry`):** If fewer than 3 high-quality matches (score $\ge 75$) were found and `attempts < 2`, the graph **loops back** to `plan_queries` with broader terms. Otherwise, it finishes and returns the ranked jobs.

### `app/graph.py`

```python
import json
import os
from functools import lru_cache
from typing import List, TypedDict

from dotenv import load_dotenv
from langchain_google_genai import ChatGoogleGenerativeAI
from langgraph.graph import END, START, StateGraph
from pydantic import BaseModel, Field
from tavily import TavilyClient

load_dotenv()


# ==========================================
# 1. Structured Output Models for the LLM
# ==========================================
class SearchQueryPlan(BaseModel):
    queries: List[str] = Field(
        description="2 to 3 targeted web search queries to find open job listings."
    )


class EvaluatedJob(BaseModel):
    title: str
    company: str
    location: str
    work_mode: str = Field(description="Remote, Hybrid, On-site, or Unknown")
    salary: str = Field(default="Not disclosed")
    apply_url: str
    match_score: int = Field(ge=0, le=100)
    why_it_fits: str = Field(description="1 concise sentence explaining the match.")
    matched_skills: List[str] = Field(default_factory=list)


class JobEvaluationResult(BaseModel):
    agent_summary: str = Field(description="1-2 sentence overview of the job search results.")
    jobs: List[EvaluatedJob]


# ==========================================
# 2. LangGraph Shared State
# ==========================================
class ScoutState(TypedDict):
    candidate_profile: dict
    search_queries: List[str]
    raw_results: List[dict]
    evaluated_jobs: List[dict]
    agent_summary: str
    attempts: int


# Lazy client initialization so importing the app or running Alembic never crashes if keys are unset
@lru_cache(maxsize=1)
def get_llm() -> ChatGoogleGenerativeAI:
    api_key = os.getenv("GOOGLE_API_KEY")
    if not api_key:
        raise RuntimeError("GOOGLE_API_KEY is not set in .env.")
    return ChatGoogleGenerativeAI(
        model="gemini-2.5-flash",
        temperature=0.2,
        google_api_key=api_key,
    )


@lru_cache(maxsize=1)
def get_tavily_client() -> TavilyClient:
    api_key = os.getenv("TAVILY_API_KEY")
    if not api_key:
        raise RuntimeError("TAVILY_API_KEY is not set in .env.")
    return TavilyClient(api_key=api_key)


# ==========================================
# 3. Graph Nodes
# ==========================================
def plan_queries_node(state: ScoutState) -> dict:
    """Node 1: Generate targeted job search queries from candidate preferences."""
    profile = state["candidate_profile"]
    attempt = state.get("attempts", 0) + 1

    strategy_hint = (
        "Be specific with role, skills, and location."
        if attempt == 1
        else "Previous search returned too few strong matches. Broaden the location or title keywords slightly."
    )

    prompt = f"""
    Create 2 to 3 web search queries to find currently open job postings for this candidate:
    - Target Role: {profile['target_role']}
    - Experience: {profile['experience_level']}
    - Work Mode: {profile['work_mode']}
    - Location: {profile.get('preferred_location') or 'Flexible'}
    - Skills: {', '.join(profile.get('skills', []))}
    - Extra Preferences: {profile.get('extra_preferences') or 'None'}

    Strategy: {strategy_hint}
    Include words like 'careers', 'hiring', or 'jobs' so results point to real openings.
    """

    planner = get_llm().with_structured_output(SearchQueryPlan)
    plan: SearchQueryPlan = planner.invoke(prompt)

    return {
        "search_queries": plan.queries,
        "attempts": attempt,
    }


def search_web_node(state: ScoutState) -> dict:
    """Node 2: Execute web searches using Tavily and deduplicate by URL."""
    tavily = get_tavily_client()
    existing_results = state.get("raw_results", [])
    seen_urls = {r["url"] for r in existing_results if "url" in r}
    new_results = list(existing_results)

    for query in state["search_queries"]:
        response = tavily.search(query=query, max_results=4, search_depth="basic")
        for item in response.get("results", []):
            url = item.get("url")
            if url and url not in seen_urls:
                seen_urls.add(url)
                new_results.append(
                    {
                        "title": item.get("title", ""),
                        "url": url,
                        "content": item.get("content", "")[:600],
                    }
                )

    return {"raw_results": new_results}


def evaluate_and_rank_node(state: ScoutState) -> dict:
    """Node 3: Score raw search results against the candidate's preferences."""
    profile = state["candidate_profile"]
    raw_results = state.get("raw_results", [])

    if not raw_results:
        return {
            "evaluated_jobs": [],
            "agent_summary": "No web results were found for the current queries.",
        }

    prompt = f"""
    You are Scoutly, an AI Job Finder Agent.
    Evaluate the following web search results for this candidate:

    CANDIDATE PROFILE:
    - Role: {profile['target_role']}
    - Experience: {profile['experience_level']}
    - Work Mode: {profile['work_mode']}
    - Location: {profile.get('preferred_location') or 'Flexible'}
    - Target Salary: {profile.get('expected_salary') or 'Not specified'}
    - Skills: {', '.join(profile.get('skills', []))}
    - Preferences: {profile.get('extra_preferences') or 'None'}

    WEB RESULTS (JSON):
    {json.dumps(raw_results, indent=2)}

    Extract up to 5 real, relevant job openings from the web results.
    Use ONLY URLs that actually appear in the web results above.
    Sort jobs from highest match_score to lowest.
    """

    evaluator = get_llm().with_structured_output(JobEvaluationResult)
    result: JobEvaluationResult = evaluator.invoke(prompt)

    sorted_jobs = sorted(
        [job.model_dump() for job in result.jobs],
        key=lambda j: j["match_score"],
        reverse=True,
    )

    return {
        "evaluated_jobs": sorted_jobs,
        "agent_summary": result.agent_summary,
    }


# ==========================================
# 4. Conditional Routing (Self-Correction Loop)
# ==========================================
def should_retry(state: ScoutState) -> str:
    """Retry with broader queries if we found fewer than 3 strong matches (max 2 attempts)."""
    strong_matches = [j for j in state.get("evaluated_jobs", []) if j["match_score"] >= 75]
    if len(strong_matches) < 3 and state.get("attempts", 0) < 2:
        return "retry"
    return "done"


# ==========================================
# 5. Compile the Graph
# ==========================================
def build_scout_graph():
    builder = StateGraph(ScoutState)

    builder.add_node("plan_queries", plan_queries_node)
    builder.add_node("search_web", search_web_node)
    builder.add_node("evaluate_and_rank", evaluate_and_rank_node)

    builder.add_edge(START, "plan_queries")
    builder.add_edge("plan_queries", "search_web")
    builder.add_edge("search_web", "evaluate_and_rank")
    builder.add_conditional_edges(
        "evaluate_and_rank",
        should_retry,
        {
            "retry": "plan_queries",
            "done": END,
        },
    )

    return builder.compile()


# Single compiled graph instance imported by services.py
scout_graph = build_scout_graph()
```

**What we are doing here:**
- `ScoutState` is the shared dictionary passed from node to node.
- `llm.with_structured_output(...)` guarantees the LLM returns valid Pydantic objects instead of unpredictable markdown text.
- `should_retry` is what makes LangGraph genuinely useful here: if the first search is too narrow, the agent automatically adapts and searches again before returning results to the user.

---

## Step 7: Business Logic & CRUD Layer (`app/services.py`)

Putting database queries and agent invocation inside `services.py` keeps `main.py` super clean and makes your code easy to unit test.

### What Is a SQLAlchemy `Session`?

A `Session` is **not** the database itself—think of it as a **temporary workspace (or single conversation/transaction)** with your PostgreSQL database for **one HTTP request**.

---

### How the Pieces Fit Together

```text
PostgreSQL       -> The actual database server storing your tables on disk
   ▲
engine           -> The connection pool (pipe) to PostgreSQL (in app/db.py)
   ▲
SessionLocal     -> The factory that produces new Sessions (in app/db.py)
   ▲
Session (db)     -> ONE active workspace/transaction for ONE API request
```

---

### Why `from sqlalchemy.orm import Session` Is in `services.py`

In `services.py`, you see:

```python
from sqlalchemy.orm import Session

def get_candidate_or_404(db: Session, candidate_id: int) -> Candidate:
    ...
```

Here, `Session` is imported for **type hinting (`db: Session`)**:
- `services.py` does **not** create the database connection itself.
- Instead, FastAPI's `Depends(get_db)` creates a fresh `Session` via `SessionLocal()` for each incoming request, passes it into the route, and the route passes `db` into `services.py`.
- Typing `db: Session` gives your IDE autocomplete (`db.scalars`, `db.get`, `db.add`, `db.commit`) and makes clear what `db` is.

---

### What a `Session` Actually Does (Think of It Like a "Staging Area")

Inside `services.py`, `db` (the `Session` instance) tracks your changes before permanently saving them to PostgreSQL:

- **`db.scalars(select(Candidate)...)` / `db.get(Candidate, id)`** — Sends a `SELECT` to PostgreSQL (modern SQLAlchemy 2.0 style) and converts the rows into Python `Candidate` objects.
- **`db.add(candidate)`** — Puts a new object into the session's **staging area** (not saved in Postgres yet!).
- **`db.commit()`** — Sends all staged `INSERT` / `UPDATE` / `DELETE` statements to PostgreSQL together as **one transaction** (either all succeed, or none do).
- **`db.refresh(candidate)`** — Pulls back Postgres-generated values like `id` and `created_at` onto your Python object.
- **`db.close()`** — Runs automatically in `get_db()`'s `finally:` block after the request finishes, returning the connection safely to the pool so other requests can reuse it.

---

### Python → SQL Mapping for `create_candidate`

`db.scalars(select(...))`, `db.add(...)`, `db.commit()`, and `db.refresh(...)` are Python abstractions that SQLAlchemy translates into real, parameterized SQL behind the scenes.

#### 1. Checking if the Email Already Exists
```python
existing = db.scalars(select(Candidate).where(Candidate.email == payload.email)).first()
```
SQLAlchemy translates this into:
```sql
SELECT candidates.*
FROM candidates
WHERE candidates.email = :email_1
LIMIT 1;
```
- `select(Candidate)` → `SELECT ... FROM candidates`
- `.where(Candidate.email == payload.email)` → `WHERE email = :email_1` *(notice it uses a safe placeholder `:email_1`, not string concatenation—that prevents SQL injection)*
- `.first()` → returns a `Candidate` Python object, or `None` if not found.

#### 2. Preparing the Python Object *(No SQL Yet)*

`Candidate(**payload.model_dump())` is a 1-line shortcut that converts a **Pydantic schema** into a **SQLAlchemy ORM object** without manually copying every field one by one:

1. **`payload.model_dump()` (Pydantic v2)** converts `CandidateCreate` into a plain Python `dict`:
   ```python
   {
       "full_name": "Rohan Mehta",
       "email": "rohan@example.com",
       "target_role": "Python Backend Developer",
       "experience_level": "Junior (1-3 yrs)",
       "work_mode": "Remote",
       "skills": ["Python", "FastAPI"],
       ...
   }
   ```
   *(In older Pydantic v1 tutorials, you'll see `.dict()`—in Pydantic v2 it's `.model_dump()`.)*

2. **`**` (Python Dictionary Unpacking)** unpacks each `"key": value` in that dictionary into `key=value` keyword arguments for `Candidate(...)`, so `Candidate(**payload.model_dump())` is identical to passing every column by hand.

> **One rule to remember:** This works cleanly because every field name in `CandidateCreate` (`schemas.py`) matches a column name in `Candidate` (`models.py`). When you later add fields like plaintext `password` (as in Part 2), exclude them first (`payload.model_dump(exclude={"password"})`) so SQLAlchemy doesn't raise `TypeError: 'password' is an invalid keyword argument for Candidate`.

#### 3. Staging, Saving & Reloading
```python
db.add(candidate)      # Stages the object in the Session (still no SQL sent)
db.commit()            # Sends INSERT + COMMIT to PostgreSQL
db.refresh(candidate)  # Reloads DB-generated fields onto `candidate`
```
- **`db.add(candidate)`** marks `candidate` as "pending insert" inside the Session.
- **`db.commit()`** executes the actual SQL:
  ```sql
  INSERT INTO candidates (full_name, email, target_role, ...)
  VALUES (:full_name, :email, :target_role, ...)
  RETURNING candidates.id;
  COMMIT;
  ```
- **`db.refresh(candidate)`** runs a `SELECT ... WHERE id = :id` so your Python `candidate` object has up-to-date values (`id`, `created_at`, `updated_at`) before returning it to FastAPI.

*(Tip: Set `echo=True` in `create_engine(...)` inside `app/db.py` to print these exact SQL queries in your terminal. Using SQLAlchemy 2.0's `select(Candidate).where(...)` instead of legacy `db.query(...)` also makes migrating to `AsyncSession` later seamless.)*

---

### Explanation of `run_job_scout_for_candidate`

This loop is the **bridge between LangGraph and PostgreSQL**: LangGraph returns plain Python dictionaries (`evaluated_jobs`), and this code turns each dictionary into a SQLAlchemy `JobMatch` database row linked to the candidate.

1. **`saved_matches: List[JobMatch] = []`** — Holds every `JobMatch` object we build so we can refresh and return them after `db.commit()`.
2. **`for job in final_state.get("evaluated_jobs", []):`** — Loops over each job dict produced by LangGraph's `evaluate_and_rank` node.
3. **`match = JobMatch(...)`** — Converts one plain dict into an in-memory SQLAlchemy `JobMatch` object linked via `candidate_id=candidate.id`, defaulting `status="discovered"`.
4. **`db.add(match)`** — Stages each `JobMatch` inside the SQLAlchemy `Session`; calling `db.commit()` **after** the loop saves all discovered jobs in **one atomic transaction**.
5. **`saved_matches.append(match)`** — Keeps a reference to each staged `JobMatch` so we can call `db.refresh(match)` after `db.commit()`.

> **Note:** In **Part 2 (`scoutly_backend_2.md`)**, we upgrade this further by adding `UniqueConstraint("candidate_id", "apply_url")` deduplication and releasing the DB connection while the slow LangGraph call runs.

---

### How Pagination (`.offset()` and `.limit()`) Works

**`.offset(skip)`** tells PostgreSQL: **"Skip the first `skip` rows before returning results."**

Together with **`.limit(limit)`** ("return at most `limit` rows"), it powers **pagination**:

- **Page 1** (`skip=0, limit=20`): skips `0` rows → returns rows **1–20**
- **Page 2** (`skip=20, limit=20`): skips `20` rows → returns rows **21–40**
- **Page 3** (`skip=40, limit=20`): skips `40` rows → returns rows **41–60**

```sql
SELECT candidates.*
FROM candidates
ORDER BY candidates.id ASC
LIMIT 20 OFFSET 20;
```

Always pair `.offset().limit()` with `.order_by(Candidate.id)` so Postgres guarantees rows stay in the same order across pages.

---

### Q&A: What Is Happening in PostgreSQL Under the Hood?

**Question:**
Take a look at the app_services.py file. "app/services.py" in 1 and 2 backend file can you tell me what is happening in terms of PostgreSQL under the hood? :" Candidate(**payload.model_dump())" what is exactly happening in terms of PostgreSQL under the hood? Tell me for all the activities that are out there. The fact is I'm not particularly good in PostgreSQL and I really wanted to understand what is happening. That's the reason I'm actually asking you to do that.

**Answer:**

### First: What Happens in PostgreSQL on `Candidate(**payload.model_dump())`?

**Nothing at all!** PostgreSQL is **not contacted**.

That line runs **100% in Python's RAM**:
1. `payload.model_dump()` turns the Pydantic request object into a plain Python `dict`.
2. `Candidate(**...)` creates a normal Python object in memory (called a *transient* object in SQLAlchemy).
3. Even the very next line—`db.add(candidate)`—**still sends zero SQL to PostgreSQL**. It only puts the object into SQLAlchemy's in-memory staging list (the *Unit of Work*).

PostgreSQL only hears about it when `db.flush()` or `db.commit()` runs.

---

### The Core Rule to Understand PostgreSQL + SQLAlchemy

Every request talks to PostgreSQL inside a **transaction** (`BEGIN` ... `COMMIT` or `ROLLBACK`). Think of a transaction like a shopping cart:
- Queries (`SELECT`) and writes (`INSERT`/`UPDATE`/`DELETE`) happen inside that cart.
- **No other user can see your writes until `COMMIT` finishes.**
- If anything goes wrong before `COMMIT`, `ROLLBACK` empties the cart and leaves the database untouched.

Here is what actually happens inside PostgreSQL for **every activity** in [app/services.py](file:///c:/Users/user/Desktop/Project_Imp_All_FDE/IMP_Learning_guide/Fastapi/Fastapi_1/app/services.py), [scoutly_backend_1.md](file:///c:/Users/user/Desktop/Project_Imp_All_FDE/IMP_Learning_guide/Fastapi/Fastapi_1/scoutly_backend_1.md#L1044-L1215), and [scoutly_backend_2.md](file:///c:/Users/user/Desktop/Project_Imp_All_FDE/IMP_Learning_guide/Fastapi/Fastapi_1/scoutly_backend_2.md#L1398-L1623):

---

### 1. Create / Sign Up a Candidate (`create_candidate` / `signup_candidate`)

1. **Check duplicate email** (`db.scalars(select(Candidate).where(Candidate.email == ...)).first()`):
   - SQLAlchemy borrows a connection from the pool, sends `BEGIN`, and runs:
     ```sql
     SELECT candidates.* FROM candidates WHERE candidates.email = $1 LIMIT 1;
     ```
   - Because `email` has `unique=True, index=True`, PostgreSQL uses a **B-Tree index** (fast lookup, no full table scan).
2. **Build & stage object** (`Candidate(...)` + `db.add(candidate)`):
   - **Zero SQL.** Pure Python RAM.
3. **Commit** (`db.commit()`):
   - SQLAlchemy flushes staged objects to PostgreSQL:
     ```sql
     INSERT INTO candidates (full_name, email, ..., skills, created_at, updated_at)
     VALUES ($1, $2, ..., ARRAY['Python', 'FastAPI'], $8, $9)
     RETURNING candidates.id;
     COMMIT;
     ```
   - Under the hood, PostgreSQL:
     1. Pulls the next unique integer from a **Sequence** (`candidates_id_seq`) for `id`.
     2. Checks all constraints (`NOT NULL`, `VARCHAR` lengths, and the `UNIQUE` index on `email`).
     3. Writes the row to disk safely via its **WAL (Write-Ahead Log)** and sends back the generated `id` via `RETURNING`.
     4. Executes `COMMIT`, making the new row visible to all other requests.
4. **If two users sign up with the exact same email at the same millisecond (`except IntegrityError`):**
   - PostgreSQL rejects the second `INSERT` with a unique-constraint error and puts that transaction in an **aborted state**.
   - `db.rollback()` sends `ROLLBACK;` to reset the connection cleanly.
5. **Refresh** (`db.refresh(candidate)`):
   - Sends `SELECT candidates.* FROM candidates WHERE candidates.id = $1;` so your Python object holds the exact values stored in Postgres.

---

### 2. Login (`authenticate_candidate` in Guide 2)

```sql
BEGIN;
SELECT candidates.* FROM candidates WHERE candidates.email = $1 LIMIT 1;
```
- Uses the B-Tree index on `email`.
- `verify_password(...)` (bcrypt) and `create_access_token(...)` (JWT) run **100% in Python**—PostgreSQL is never touched again. When the request ends, `get_db()` calls `db.close()`, which sends `ROLLBACK` (ending the read-only transaction) and returns the connection to the pool.

---

### 3. Get One Candidate (`get_candidate_or_404` / `get_candidate_or_raise`)

- `db.get(Candidate, candidate_id)` first checks SQLAlchemy's in-memory **Identity Map** (if this request already loaded candidate `#1`, it skips Postgres completely).
- Otherwise it runs:
  ```sql
  SELECT candidates.* FROM candidates WHERE candidates.id = $1;
  ```
- Uses the **Primary Key index** (fastest possible lookup in Postgres).

---

### 4. List & Paginate Candidates (`list_candidates` in Guide 1 & [app/services.py](file:///c:/Users/user/Desktop/Project_Imp_All_FDE/IMP_Learning_guide/Fastapi/Fastapi_1/app/services.py#L36-L43))

```sql
SELECT candidates.*
FROM candidates
ORDER BY candidates.id ASC
LIMIT 20 OFFSET 0;
```
- PostgreSQL walks the `id` index in ascending order, skips `skip` rows, and sends back up to `limit` rows. (Without `ORDER BY`, Postgres can return rows in arbitrary physical disk order, causing duplicates or missing rows across pages.)

---

### 5. Update Candidate (`update_candidate` — `PATCH`)

1. `get_candidate_or_404` runs `SELECT ... WHERE id = $1` to load the row.
2. `setattr(candidate, field, value)` — **Zero SQL.** SQLAlchemy just marks those attributes as "dirty" in memory.
3. `db.commit()` sends an `UPDATE` with **only the fields that actually changed** (plus `updated_at` from `onupdate`):
   ```sql
   UPDATE candidates
   SET target_role = $1, skills = $2, updated_at = $3
   WHERE candidates.id = $4;
   COMMIT;
   ```
   - Inside PostgreSQL (**MVCC**): Postgres takes a brief row-level lock on that row, writes a new version of the row (so concurrent readers still see a consistent snapshot), updates affected indexes, and releases the lock on `COMMIT`.
4. `db.refresh(candidate)` runs `SELECT ... WHERE id = $1` to sync the Python object.

---

### 6. Delete Candidate (`delete_candidate`)

1. `SELECT ... WHERE id = $1` loads the candidate.
2. `db.delete(candidate)` — **Zero SQL.** Just marks the object for deletion in memory.
3. `db.commit()` runs:
   ```sql
   DELETE FROM job_matches WHERE job_matches.candidate_id = $1;
   DELETE FROM candidates WHERE candidates.id = $1;
   COMMIT;
   ```
   - Because `job_matches.candidate_id` has `ForeignKey("candidates.id", ondelete="CASCADE")`, PostgreSQL itself guarantees no orphaned `job_matches` rows can remain even if a candidate is deleted directly via SQL.

---

### 7. AI Job Scouting (`get_scout_input` → `scout_graph` → `save_scout_results`)

This is the most important pattern in Guide 2 ([scoutly_backend_2.md](file:///c:/Users/user/Desktop/Project_Imp_All_FDE/IMP_Learning_guide/Fastapi/Fastapi_1/scoutly_backend_2.md#L1493-L1586)):

1. **Short Read Session (`get_scout_input`):**
   ```sql
   BEGIN;
   SELECT candidates.* FROM candidates WHERE candidates.id = $1;
   SELECT job_matches.apply_url FROM job_matches WHERE job_matches.candidate_id = $1;
   ROLLBACK; -- connection returned to pool immediately!
   ```
   - The second query uses the index on `job_matches.candidate_id`.
2. **LangGraph Runs (`scout_graph.invoke(...)`):**
   - **Zero PostgreSQL activity.** No connection is held while Gemini and Tavily run for 10–25 seconds, so other users aren't blocked.
3. **Short Write Session (`save_scout_results`):**
   - Checks existing URLs again (`SELECT apply_url ...`).
   - For each newly discovered job, `JobMatch(...)` is pure Python RAM, then `with db.begin_nested(): db.add(match); db.flush()` sends:
     ```sql
     SAVEPOINT sa_savepoint_1;
     INSERT INTO job_matches (candidate_id, title, company, ..., apply_url, ...)
     VALUES ($1, $2, $3, ..., $7, ...)
     RETURNING job_matches.id;
     RELEASE SAVEPOINT sa_savepoint_1;
     ```
   - **Why `SAVEPOINT`?** In PostgreSQL, if *one* `INSERT` fails a `UniqueConstraint` (`uq_candidate_job_url`), Postgres normally aborts the **entire transaction**—meaning the other 4 valid jobs would be lost too. A `SAVEPOINT` lets Postgres run `ROLLBACK TO SAVEPOINT sa_savepoint_1` for just the duplicate row while keeping the rest of the batch alive.
   - Finally `db.commit()` sends `COMMIT;`, persisting all new matches atomically.

---

### 8. Job Match CRUD (`list_candidate_jobs`, `update_job_status`, `delete_job_match`)

- **`list_candidate_jobs`**:
  ```sql
  SELECT job_matches.*
  FROM job_matches
  WHERE job_matches.candidate_id = $1
    AND job_matches.status = $2   -- only added if status_filter is provided
  ORDER BY job_matches.match_score DESC;
  ```
  Postgres uses the `candidate_id` index to pull only that candidate's rows, filters by `status` if requested, and sorts them by `match_score` descending.
- **`update_job_status`**:
  `SELECT ... WHERE id = $1` → Python checks ownership (`job.candidate_id != candidate_id`) → `UPDATE job_matches SET status = $1 WHERE id = $2;` → `COMMIT;`.
- **`delete_job_match`**:
  `SELECT ... WHERE id = $1` → ownership check → `DELETE FROM job_matches WHERE id = $1;` → `COMMIT;`.

---

### Quick Cheat Sheet: Python RAM vs. PostgreSQL

| Python Line | Touches PostgreSQL? | What Happens |
| :--- | :---: | :--- |
| `Candidate(**payload.model_dump())` | **No** | Creates a Python object in RAM |
| `db.add(obj)` / `db.delete(obj)` / `setattr(...)` | **No** | Stages insert/delete/change inside the `Session` |
| `db.get(...)` / `db.scalars(select(...))` | **Yes** | Sends `SELECT` (starts a transaction with `BEGIN` if none is open) |
| `db.flush()` | **Yes** | Sends `INSERT`/`UPDATE`/`DELETE` to Postgres, **still uncommitted** |
| `db.begin_nested()` | **Yes** | Sends `SAVEPOINT` (sub-transaction inside the main transaction) |
| `db.commit()` | **Yes** | Flushes any remaining changes + sends `COMMIT` (permanently saved) |
| `db.rollback()` | **Yes** | Sends `ROLLBACK` (discards uncommitted changes & releases locks) |
| `db.refresh(obj)` | **Yes** | Sends `SELECT` to reload DB values onto the Python object |

**Best way to see this live:** Temporarily set `echo=True` inside `create_engine(...)` in `app/db.py`, start `uvicorn app.main:app --reload`, and hit each endpoint in Swagger UI—SQLAlchemy will print the exact `BEGIN`, `SELECT`, `INSERT`, `UPDATE`, `DELETE`, and `COMMIT` statements in your terminal as they happen.

---

### Part 1: What Happens Step-by-Step on `candidate = Candidate(**payload.model_dump())`?

Think of it as **transferring items from one box (Pydantic) into another box (SQLAlchemy)**, because SQLAlchemy's `db.add(...)` only accepts SQLAlchemy objects—not Pydantic objects.

Here is the full chain from start to finish:

```text
1. HTTP Request (raw JSON text from Swagger / Frontend)
        │   FastAPI parses & validates it automatically
        ▼
2. payload  (Pydantic object: CandidateCreate)
        │   payload.model_dump()  --> converts Pydantic object into a plain Python dict
        ▼
3. {"full_name": "Rohan Mehta", "email": "rohan@example.com", "skills": ["Python"], ...}
        │   **  --> unpacks each "key": value into key=value keyword arguments
        ▼
4. Candidate(full_name="Rohan Mehta", email="rohan@example.com", skills=["Python"], ...)
        │   SQLAlchemy creates an ORM object in Python RAM (still no DB call!)
        ▼
5. candidate  (SQLAlchemy ORM object, ready for db.add(candidate) + db.commit())
```

Breaking down the two operations on that single line:
- **`payload.model_dump()`** — Takes the Pydantic `CandidateCreate` object and turns it into a **normal Python `dict`**.
- **`**` (dictionary unpacking)** — Tells Python: *"Take every key/value pair in this dict and pass them as named arguments (`full_name=..., email=...`) into `Candidate(...)`."*
- **`Candidate(...)`** — Calls SQLAlchemy's model constructor in Python memory, creating a `Candidate` object that SQLAlchemy knows how to turn into an `INSERT INTO candidates ...` row when you later call `db.add(candidate)` and `db.commit()`.

*(Why we can't skip straight to `db.add(payload)`: `payload` is a Pydantic validation class; it doesn't know which PostgreSQL table it belongs to or how to track DB changes. `Candidate` does.)*

---

### Part 2: Clearing Up `model_dump` vs JSON ↔ Dict Forever

The confusion usually comes from mixing up **Pydantic v2's methods** with **Python's built-in `json` module**. Put them side by side and it becomes super simple:

#### 1. Pydantic v2 (converting to/from a Pydantic model)
| Direction | Method | Input → Output |
| :--- | :--- | :--- |
| **OUT** to dict | `payload.model_dump()` | Pydantic model **→ Python `dict`** |
| **OUT** to JSON | `payload.model_dump_json()` | Pydantic model **→ JSON `str`** |
| **IN** from dict / ORM | `CandidateCreate.model_validate(d)` | Python `dict` (or ORM obj) **→ Pydantic model** |
| **IN** from JSON | `CandidateCreate.model_validate_json(s)` | JSON `str` **→ Pydantic model** |

#### 2. Python's built-in `json` module (converting dict ↔ JSON string directly)
| Direction | Method | Input → Output |
| :--- | :--- | :--- |
| **JSON → Dict** | `json.loads(s)` (**load** **s**tring) | JSON `str` **→ Python `dict`** |
| **Dict → JSON** | `json.dumps(d)` (**dump** **s**tring) | Python `dict` **→ JSON `str`** |

---

### The 1-Second Memory Trick
- **`dump` = going OUT** (emptying a Python/Pydantic object out).
  - Plain `model_dump()` → outputs a **Python `dict`**.
  - Ends with `_json` or `s` (`model_dump_json()`, `json.dumps()`) → outputs a **JSON string**.
- **`load` / `validate` = coming IN** (loading data into Python/Pydantic).
  - `json.loads()` → JSON string **in**, Python `dict` **out**.
  - `model_validate()` / `model_validate_json()` → dict or JSON string **in**, Pydantic model **out**.

So in `Candidate(**payload.model_dump())`, we use **`model_dump()`** (not `model_dump_json()`) because `**` needs a **Python `dict`**, not a JSON string!

---

### What Is `db.scalars`?

In SQLAlchemy 2.0, **`scalars`** just means **"unwrap each row tuple and give me the single object/value directly."**

### Why It Exists (Look at the Difference)

When you use raw `db.execute(...)`, SQLAlchemy always wraps each row in a **tuple** (because SQL lets you select multiple columns at once):

```python
# db.execute() -> wraps every result in a 1-item tuple:
db.execute(select(Candidate)).all()
# [(Candidate(id=1),), (Candidate(id=2),)]   <-- annoying tuples!

# db.scalars() -> unwraps the tuple automatically:
db.scalars(select(Candidate)).all()
# [Candidate(id=1), Candidate(id=2)]         <-- clean Candidate objects!
```

Same thing when selecting a single column:
```python
db.execute(select(JobMatch.apply_url)).all()
# [("https://a.com",), ("https://b.com",)]

db.scalars(select(JobMatch.apply_url)).all()
# ["https://a.com", "https://b.com"]
```

---

### Quick Cheat Sheet: `execute` vs `scalars` vs `scalar`

| Method | What It Returns | When to Use |
| :--- | :--- | :--- |
| `db.execute(stmt)` | Row **tuples**: `[("Rohan", "FastAPI Dev"), ...]` | Selecting **2+ columns/tables** (`select(Candidate.full_name, JobMatch.title)`) |
| `db.scalars(stmt)` | **Many** unwrapped items (call `.all()` or `.first()`) | Selecting **1 model or 1 column** (`select(Candidate)`, `select(JobMatch.apply_url)`) |
| `db.scalar(stmt)` | **One** single unwrapped value (shortcut for `scalars().first()`) | Single-value queries like `select(func.count()).select_from(JobMatch)` → `42` |

**Memory trick:** `scalars` = *"strip the tuple wrapper off each row."*

---

### `app/services.py`

```python
from typing import List, Optional
from fastapi import HTTPException, status
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.graph import scout_graph
from app.models import Candidate, JobMatch
from app.schemas import CandidateCreate, CandidateUpdate


# ==========================================
# Candidate CRUD
# ==========================================
def create_candidate(db: Session, payload: CandidateCreate) -> Candidate:
    existing = db.scalars(
        select(Candidate).where(Candidate.email == payload.email)
    ).first()
    if existing:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="A candidate with this email already exists.",
        )

    candidate = Candidate(**payload.model_dump())
    db.add(candidate)
    try:
        db.commit()
    except IntegrityError:
        db.rollback()
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="A candidate with this email already exists.",
        )
    db.refresh(candidate)
    return candidate


def list_candidates(db: Session, skip: int = 0, limit: int = 20) -> List[Candidate]:
    return list(
        db.scalars(
            select(Candidate).order_by(Candidate.id).offset(skip).limit(limit)
        ).all()
    )


def get_candidate_or_404(db: Session, candidate_id: int) -> Candidate:
    candidate = db.get(Candidate, candidate_id)
    if not candidate:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Candidate {candidate_id} not found.",
        )
    return candidate


def update_candidate(db: Session, candidate_id: int, payload: CandidateUpdate) -> Candidate:
    candidate = get_candidate_or_404(db, candidate_id)
    update_data = payload.model_dump(exclude_unset=True)  # Only update fields actually sent

    for field, value in update_data.items():
        setattr(candidate, field, value)

    db.commit()
    db.refresh(candidate)
    return candidate


def delete_candidate(db: Session, candidate_id: int) -> None:
    candidate = get_candidate_or_404(db, candidate_id)
    db.delete(candidate)
    db.commit()


# ==========================================
# LangGraph Job Scouting Service
# ==========================================
def run_job_scout_for_candidate(db: Session, candidate_id: int) -> dict:
    candidate = get_candidate_or_404(db, candidate_id)

    # 1. Prepare initial LangGraph state from DB record
    initial_state = {
        "candidate_profile": {
            "full_name": candidate.full_name,
            "target_role": candidate.target_role,
            "experience_level": candidate.experience_level,
            "work_mode": candidate.work_mode,
            "preferred_location": candidate.preferred_location,
            "expected_salary": candidate.expected_salary,
            "skills": list(candidate.skills),
            "extra_preferences": candidate.extra_preferences,
        },
        "search_queries": [],
        "raw_results": [],
        "evaluated_jobs": [],
        "agent_summary": "",
        "attempts": 0,
    }

    # Release the DB transaction/connection back to the pool during the slow LLM + web search call
    db.rollback()

    # 2. Run the compiled LangGraph workflow
    final_state = scout_graph.invoke(initial_state)

    # 3. Persist newly discovered jobs into PostgreSQL
    saved_matches: List[JobMatch] = []
    for job in final_state.get("evaluated_jobs", []):
        match = JobMatch(
            candidate_id=candidate_id,
            title=job["title"][:200],
            company=job["company"][:150],
            location=job["location"][:150],
            work_mode=job["work_mode"][:50],
            salary=job.get("salary")[:100] if job.get("salary") else None,
            apply_url=job["apply_url"],
            match_score=job["match_score"],
            why_it_fits=job["why_it_fits"],
            matched_skills=job.get("matched_skills", []),
            status="discovered",
        )
        db.add(match)
        saved_matches.append(match)

    db.commit()
    for match in saved_matches:
        db.refresh(match)

    return {
        "candidate_id": candidate_id,
        "agent_summary": final_state.get("agent_summary", ""),
        "attempts_used": final_state.get("attempts", 1),
        "jobs_found": saved_matches,
    }


# ==========================================
# Job Match CRUD
# ==========================================
def list_candidate_jobs(
    db: Session, candidate_id: int, status_filter: Optional[str] = None
) -> List[JobMatch]:
    get_candidate_or_404(db, candidate_id)
    stmt = select(JobMatch).where(JobMatch.candidate_id == candidate_id)
    if status_filter:
        stmt = stmt.where(JobMatch.status == status_filter)
    return list(db.scalars(stmt.order_by(JobMatch.match_score.desc())).all())


def update_job_status(db: Session, job_id: int, new_status: str) -> JobMatch:
    job = db.get(JobMatch, job_id)
    if not job:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Job match {job_id} not found.",
        )
    job.status = new_status
    db.commit()
    db.refresh(job)
    return job


def delete_job_match(db: Session, job_id: int) -> None:
    job = db.get(JobMatch, job_id)
    if not job:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Job match {job_id} not found.",
        )
    db.delete(job)
    db.commit()
```

**What we are doing here:**
- Notice `payload.model_dump(exclude_unset=True)` in `update_candidate`. That's a classic FastAPI best practice—it ensures a `PATCH` request only modifies the exact fields the user sent, without accidentally overwriting other columns with `None`.
- `run_job_scout_for_candidate` bridges the database and AI layers: it loads the candidate from Postgres, invokes `scout_graph`, saves the discovered jobs back into Postgres, and returns the persisted records.

---

## Step 8: FastAPI Entrypoint (`app/main.py`)

Finally, we connect everything to clean REST endpoints in `main.py`.

### `app/main.py`

```python
from typing import List, Optional
from fastapi import Depends, FastAPI, Query, status
from sqlalchemy.orm import Session

from app import schemas, services
from app.db import get_db

app = FastAPI(
    title="Scoutly API",
    description="B2C AI Job Finder powered by FastAPI, PostgreSQL, Alembic, and LangGraph.",
    version="1.0.0",
)


@app.get("/health", tags=["System"])
def health_check():
    return {"status": "ok", "service": "scoutly-api"}


# ==========================================
# Candidate CRUD Endpoints
# ==========================================
@app.post(
    "/candidates",
    response_model=schemas.CandidateResponse,
    status_code=status.HTTP_201_CREATED,
    tags=["Candidates"],
)
def create_candidate(payload: schemas.CandidateCreate, db: Session = Depends(get_db)):
    return services.create_candidate(db, payload)


@app.get(
    "/candidates",
    response_model=List[schemas.CandidateResponse],
    tags=["Candidates"],
)
def list_candidates(
    skip: int = Query(default=0, ge=0),
    limit: int = Query(default=20, ge=1, le=100),
    db: Session = Depends(get_db),
):
    return services.list_candidates(db, skip=skip, limit=limit)


@app.get(
    "/candidates/{candidate_id}",
    response_model=schemas.CandidateResponse,
    tags=["Candidates"],
)
def get_candidate(candidate_id: int, db: Session = Depends(get_db)):
    return services.get_candidate_or_404(db, candidate_id)


@app.patch(
    "/candidates/{candidate_id}",
    response_model=schemas.CandidateResponse,
    tags=["Candidates"],
)
def update_candidate(
    candidate_id: int, payload: schemas.CandidateUpdate, db: Session = Depends(get_db)
):
    return services.update_candidate(db, candidate_id, payload)


@app.delete(
    "/candidates/{candidate_id}",
    status_code=status.HTTP_204_NO_CONTENT,
    tags=["Candidates"],
)
def delete_candidate(candidate_id: int, db: Session = Depends(get_db)):
    services.delete_candidate(db, candidate_id)


# ==========================================
# AI Job Finder Agent Endpoint (LangGraph)
# ==========================================
@app.post(
    "/candidates/{candidate_id}/scout",
    response_model=schemas.AgentScoutResponse,
    tags=["AI Job Agent"],
)
def scout_jobs(candidate_id: int, db: Session = Depends(get_db)):
    """Triggers the LangGraph agent to search, score, and persist jobs for this candidate."""
    return services.run_job_scout_for_candidate(db, candidate_id)


# ==========================================
# Job Matches CRUD Endpoints
# ==========================================
@app.get(
    "/candidates/{candidate_id}/jobs",
    response_model=List[schemas.JobMatchResponse],
    tags=["Job Matches"],
)
def list_jobs(
    candidate_id: int,
    status_filter: Optional[schemas.JobStatus] = Query(default=None, alias="status"),
    db: Session = Depends(get_db),
):
    return services.list_candidate_jobs(db, candidate_id, status_filter=status_filter)


@app.patch(
    "/jobs/{job_id}/status",
    response_model=schemas.JobMatchResponse,
    tags=["Job Matches"],
)
def update_job_status(
    job_id: int,
    payload: schemas.JobMatchStatusUpdate,
    db: Session = Depends(get_db),
):
    return services.update_job_status(db, job_id, payload.status)


@app.delete(
    "/jobs/{job_id}",
    status_code=status.HTTP_204_NO_CONTENT,
    tags=["Job Matches"],
)
def delete_job(job_id: int, db: Session = Depends(get_db)):
    services.delete_job_match(db, job_id)
```

**What we are doing here:**
- Because we use synchronous SQLAlchemy and synchronous `scout_graph.invoke()`, every route is defined with standard `def` (not `async def`). FastAPI automatically runs `def` routes in an external threadpool so slow LLM/database calls never block the main event loop.
- Every endpoint has an explicit `response_model`, giving you automatic serialization, security against leaking extra fields, and interactive OpenAPI documentation.

---

## Step 9: Run & Test the API

Start the FastAPI server:

```bash
uvicorn app.main:app --reload
```

Open **`http://127.0.0.1:8000/docs`** in your browser to use the interactive Swagger UI, or test the full lifecycle with `curl`:

### 1. Create a Candidate (CRUD - Create)

```bash
curl -X POST http://127.0.0.1:8000/candidates \
  -H "Content-Type: application/json" \
  -d '{
    "full_name": "Rohan Mehta",
    "email": "rohan@example.com",
    "target_role": "Python Backend Developer",
    "experience_level": "Junior (1-3 yrs)",
    "work_mode": "Remote",
    "preferred_location": "India",
    "expected_salary": "15 LPA",
    "skills": ["Python", "FastAPI", "PostgreSQL", "Docker"],
    "extra_preferences": "Prefer AI or SaaS startups"
  }'
```

### 2. Trigger the LangGraph Job Finder Agent

```bash
curl -X POST http://127.0.0.1:8000/candidates/1/scout
```

### 3. View & Update Saved Jobs (CRUD - Read & Update)

```bash
# List all discovered jobs sorted by match_score
curl http://127.0.0.1:8000/candidates/1/jobs

# Mark job #1 as "applied"
curl -X PATCH http://127.0.0.1:8000/jobs/1/status \
  -H "Content-Type: application/json" \
  -d '{"status": "applied"}'
```

---

## Summary: How Everything Connects

1. **Client** sends a JSON request to **`main.py`** $\rightarrow$ validated by **`schemas.py`**.
2. **`main.py`** injects a Postgres session from **`db.py`** and delegates work to **`services.py`**.
3. **`services.py`** reads/writes **`models.py`** tables (managed by **Alembic**) and, when `/scout` is called, passes the candidate's preferences into **`graph.py`**.
4. **`graph.py`** runs the multi-step **LangGraph** agent (Query Planning $\rightarrow$ Live Web Search $\rightarrow$ Structured Scoring $\rightarrow$ Retry Loop if needed) and hands the ranked results back to **`services.py`** to save into PostgreSQL.