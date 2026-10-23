"""Find answers the calculator would show as raw LaTeX.

  ask     send each question in a file (one per line) to ChatGPT exactly as the
          page host does (calculator system prompt, reasoning default, no web
          tools) and append {question, answer} to var/render-corpus/answers.json
  render  draw every saved answer (plus SAMPLES below) with the page host's
          render settings, save PNGs, and list each math segment mathtext
          rejected (those are drawn as raw text on the calculator)

Never touches USB or the calculator.  `ask` uses the signed-in ChatGPT plan.
"""
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
OUT = ROOT / "var" / "render-corpus"
ANSWERS = OUT / "answers.json"

# Hand-written forms ChatGPT is known to produce.
SAMPLES = [
    r"\[ 3\sqrt{27}=3\sqrt{9\cdot3} =3\cdot3\sqrt3 =\boxed{9\sqrt3}. \]",
    r"$\frac12 + \sqrt[3]27 + x^\frac12 + \sqrt\frac12$",
    r"\[ \nabla_w L = X^\top (Xw - y), \quad \|x\|_2^2 = \sum_i x_i^2 \]",
    r"\[ H = \begin{bmatrix} 2 & 1 \\ 1 & 2 \end{bmatrix} \succeq 0 \]",
    r"\[ \begin{aligned} z_1 &= W_0 x + b_0 \\ a_1 &= \mathrm{ReLU}(z_1) \end{aligned} \]",
    r"\[ f(x)=\begin{cases} x & x>0 \\ 0 & x\le 0 \end{cases} \]",
    r"$\delta = p - y$, $\frac{\partial L}{\partial W} = \delta x^{\mathsf T}$",
    r"$\sigma'(z) = \sigma(z)\,(1-\sigma(z))$ and $\tanh'(z) = 1-\tanh^2 z$",
    r"\[ \lVert w \rVert_1 = \sum_{j=1}^{d} |w_j|, \quad \operatorname{argmax}_k p_k \]",
    r"\[ \text{Out} = \left\lfloor \frac{d+2p-k}{s} \right\rfloor + 1 \]",
    r"$\mathbb{E}[\nabla \ell_j] = g$, $\mathbf{x} \odot \mathbf{y}$, $\hat y \approx y$",
    r"\[ \int_0^1 x^2\,dx = \left.\frac{x^3}{3}\right|_0^1 = \tfrac13 \]",
    r"\[ \lim_{x\to 0} \frac{\sin x}{x} = 1 \]",
    r"\[ A^{-1} = \frac{1}{ad-bc}\begin{pmatrix} d & -b \\ -c & a \end{pmatrix} \]",
]


def ask(path):
    from bridge.chatgpt_backend import ChatGPTPlanBackend
    from bridge.pagehost import SYSTEM_PROMPT
    OUT.mkdir(parents=True, exist_ok=True)
    saved = json.loads(ANSWERS.read_text(encoding="utf-8")) if ANSWERS.exists() else []
    backend = ChatGPTPlanBackend()
    for question in Path(path).read_text(encoding="utf-8").splitlines():
        if not question.strip():
            continue
        messages = [dict(role="system", content=SYSTEM_PROMPT), dict(role="user", content=question)]
        answer = backend.complete(messages)
        saved.append(dict(question=question, model=backend.model, answer=answer))
        ANSWERS.write_text(json.dumps(saved, indent=1, ensure_ascii=False), encoding="utf-8")
        print("asked:", question, flush=True)


def render_all():
    from bridge import render
    cfg = render.RenderConfig.from_env(max_height=3000, info_ink=0)   # as bridge/pagehost.py
    failures = []
    original = render._math_segment

    def watched(latex, *args, **kwargs):
        try:
            return original(latex, *args, **kwargs)
        except render._MathError as exc:
            failures.append((current, latex.strip(), str(exc).splitlines()[-1][:100]))
            raise

    render._math_segment = watched
    # Unknown commands are redrawn as their name (\tfrac -> "tfrac"): list them.
    unknown = []
    raster = render._mathtext_raster

    def watched_raster(parser, latex, *args, **kwargs):
        try:
            return raster(parser, latex, *args, **kwargs)
        except Exception as exc:
            import re
            found = re.search(r"Unknown symbol: (\\[A-Za-z]+)", str(exc))
            if found:
                unknown.append((current, found.group(1)))
            raise

    render._mathtext_raster = watched_raster
    items = [("sample", s) for s in SAMPLES]
    if ANSWERS.exists():
        items += [(a["question"], a["answer"]) for a in json.loads(ANSWERS.read_text(encoding="utf-8"))]
    OUT.mkdir(parents=True, exist_ok=True)
    for number, (question, text) in enumerate(items):
        current = f"#{number} {question[:60]}"
        image = render.render_markdown(text, cfg)
        image.save(OUT / f"{number:03d}.png")
    for where, latex, error in failures:
        print(f"RAW  {where}\n     {latex[:160]}\n     {error}")
    for where, name in sorted(set(unknown)):
        print(f"NAME {where}\n     {name} drawn as the word {name[1:]!r}")
    print(f"{len(items)} answers, {len(failures)} math segments shown as raw text, "
          f"{len(set(unknown))} unknown commands drawn as words; PNGs in {OUT}")
    return 1 if failures or unknown else 0


if __name__ == "__main__":
    if sys.argv[1:2] == ["ask"] and len(sys.argv) == 3:
        ask(sys.argv[2])
    elif sys.argv[1:] == ["render"]:
        sys.exit(render_all())
    else:
        print(__doc__)
        sys.exit(2)
