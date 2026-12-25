"""Structured Basic-to-Advanced learning roadmaps (mindmaps) for the Quiz Bot."""

from typing import Any, Dict, List, Optional
from pydantic import BaseModel


class RoadmapStep(BaseModel):
    step_id: str
    track: str
    stage: str
    concept: str
    summary_hint: str


CSHARP_ROADMAP: List[RoadmapStep] = [
    RoadmapStep(
        step_id="cs-01",
        track="C#",
        stage="Foundations",
        concept="What is C# & .NET?",
        summary_hint="Explain in plain English what C# (the language) and .NET (the platform/runtime) are, and what apps they build.",
    ),
    RoadmapStep(
        step_id="cs-02",
        track="C#",
        stage="Foundations",
        concept=".NET Framework vs .NET Core (.NET 8+)",
        summary_hint="Compare legacy Windows-only .NET Framework with modern cross-platform .NET Core / .NET 8+ and when each is used.",
    ),
    RoadmapStep(
        step_id="cs-03",
        track="C#",
        stage="Foundations",
        concept="How C# Code Runs (IL, CLR & JIT)",
        summary_hint="Trace how C# source code compiles to IL and how the CLR + JIT turns it into machine code at runtime.",
    ),
    RoadmapStep(
        step_id="cs-04",
        track="C#",
        stage="Foundations",
        concept="Value Types vs Reference Types (Stack vs Heap)",
        summary_hint="Explain int/struct vs class/string, how copying behaves, and why Stack vs Heap matters.",
    ),
    RoadmapStep(
        step_id="cs-05",
        track="C#",
        stage="Foundations",
        concept="string Immutability & StringBuilder",
        summary_hint="Explain why C# strings cannot change in place and when StringBuilder saves memory in loops.",
    ),
    RoadmapStep(
        step_id="cs-06",
        track="C#",
        stage="OOP & Core Language",
        concept="Classes vs Structs vs Records",
        summary_hint="Compare reference-type classes, lightweight value-type structs, and value-equality immutable records.",
    ),
    RoadmapStep(
        step_id="cs-07",
        track="C#",
        stage="OOP & Core Language",
        concept="Interfaces vs Abstract Classes",
        summary_hint="Explain 'can-do' contracts (interfaces) vs shared base behavior/state (abstract classes) and when to pick each.",
    ),
    RoadmapStep(
        step_id="cs-08",
        track="C#",
        stage="OOP & Core Language",
        concept="Generics (List<T> vs ArrayList)",
        summary_hint="Explain type safety, avoiding boxing/unboxing, and writing reusable generic classes/methods.",
    ),
    RoadmapStep(
        step_id="cs-09",
        track="C#",
        stage="OOP & Core Language",
        concept="Delegates, Action/Func & Lambdas",
        summary_hint="Explain passing methods as variables using Action, Func, and concise lambda expressions.",
    ),
    RoadmapStep(
        step_id="cs-10",
        track="C#",
        stage="OOP & Core Language",
        concept="LINQ & Deferred Execution",
        summary_hint="Explain IEnumerable deferred execution vs ToList() immediate execution and common interview traps.",
    ),
    RoadmapStep(
        step_id="cs-11",
        track="C#",
        stage="Memory, Async & Reliability",
        concept="Garbage Collection & IDisposable (using)",
        summary_hint="Explain managed memory cleanup by GC vs unmanaged resources (DB/files) freed deterministically via using/IDisposable.",
    ),
    RoadmapStep(
        step_id="cs-12",
        track="C#",
        stage="Memory, Async & Reliability",
        concept="Exception Handling Best Practices",
        summary_hint="Explain 'throw;' vs 'throw ex;' (preserving stack trace), specific catch blocks, and avoiding empty catches.",
    ),
    RoadmapStep(
        step_id="cs-13",
        track="C#",
        stage="Memory, Async & Reliability",
        concept="async / await & Task Basics",
        summary_hint="Explain how async/await frees threads during I/O without blocking, and why async void is avoided.",
    ),
    RoadmapStep(
        step_id="cs-14",
        track="C#",
        stage="Memory, Async & Reliability",
        concept="CancellationToken & Avoiding Deadlocks",
        summary_hint="Explain cancelling abandoned HTTP/DB work cleanly with CancellationToken and why .Result/.Wait() can deadlock.",
    ),
    RoadmapStep(
        step_id="cs-15",
        track="C#",
        stage="ASP.NET Core & Backend",
        concept="ASP.NET Core Middleware Pipeline",
        summary_hint="Explain how HTTP requests flow through ordered middleware (UseRouting, UseAuthentication, custom middleware) and short-circuiting.",
    ),
    RoadmapStep(
        step_id="cs-16",
        track="C#",
        stage="ASP.NET Core & Backend",
        concept="Dependency Injection Lifetimes",
        summary_hint="Compare Transient, Scoped (per-request), and Singleton lifetimes and the captive-dependency pitfall.",
    ),
    RoadmapStep(
        step_id="cs-17",
        track="C#",
        stage="ASP.NET Core & Backend",
        concept="REST APIs & Idempotency",
        summary_hint="Explain what idempotency means for GET/PUT/DELETE vs POST, why retries need it, and Idempotency-Key.",
    ),
    RoadmapStep(
        step_id="cs-18",
        track="C#",
        stage="ASP.NET Core & Backend",
        concept="Entity Framework Core (AsNoTracking & N+1)",
        summary_hint="Explain read-only AsNoTracking() speedups and how Include() prevents N+1 database queries.",
    ),
    RoadmapStep(
        step_id="cs-19",
        track="C#",
        stage="ASP.NET Core & Backend",
        concept="IHttpClientFactory & Caching",
        summary_hint="Explain why 'using new HttpClient()' causes socket exhaustion and how IHttpClientFactory + caching scale APIs.",
    ),
]

ROADMAPS_BY_TRACK: Dict[str, List[RoadmapStep]] = {
    "C#": CSHARP_ROADMAP,
}


def get_roadmap_steps(track: str = "C#") -> List[RoadmapStep]:
    """Return the ordered list of steps for a roadmap track."""
    return list(ROADMAPS_BY_TRACK.get(track, CSHARP_ROADMAP))


def get_step_index_by_id(step_id: str, track: str = "C#") -> Optional[int]:
    """Return the 0-based index of `step_id` within `track`, or None if not found."""
    steps = get_roadmap_steps(track)
    target = (step_id or "").strip()
    for idx, step in enumerate(steps):
        if step.step_id == target:
            return idx
    return None


def get_step_context(step_index: int, track: str = "C#") -> Dict[str, Any]:
    """Return current, previous, and next RoadmapStep metadata for a 0-based index."""
    steps = get_roadmap_steps(track)
    total = len(steps)
    safe_idx = max(0, min(int(step_index), total - 1)) if total else 0
    current = steps[safe_idx]
    previous = steps[safe_idx - 1] if safe_idx > 0 else None
    next_step = steps[safe_idx + 1] if safe_idx + 1 < total else None
    return {
        "track": current.track,
        "index": safe_idx,
        "total": total,
        "current": current,
        "previous": previous,
        "next": next_step,
    }


def get_next_step_index(current_index: int, track: str = "C#") -> int:
    """Advance to the next step index, wrapping to 0 after the final step."""
    steps = get_roadmap_steps(track)
    if not steps:
        return 0
    return (int(current_index) + 1) % len(steps)
