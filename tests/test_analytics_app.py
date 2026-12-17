from dataclasses import replace
from pathlib import Path

import pytest

from r2p.analytics import flow_links, load_inbox, results_frame, simulate, supplier_scorecard, sweep
from r2p.evaluate import run
from r2p.generate import build
from r2p.match import Policy
from r2p.store import Store


@pytest.fixture(scope="module")
def data(tmp_path_factory) -> Path:
    d = tmp_path_factory.mktemp("inbox")
    build(n_sets=60, seed=21, out=d)
    run("template", data_dir=d, write=False)
    return d


def test_default_policy_simulation_matches_labels(data):
    inv, ctx = load_inbox(data)
    m = simulate(Policy.load(), inv, ctx)
    assert m["false_auto_approve"] == 0 and m["false_holds"] == 0


def test_looser_price_tolerance_trades_control_for_speed(data):
    inv, ctx = load_inbox(data)
    p = Policy.load()
    loose = simulate(replace(p, price_pct=0.5, price_line_abs_cap=1e12), inv, ctx)
    tight = simulate(replace(p, price_pct=0.0), inv, ctx)
    base = simulate(p, inv, ctx)
    assert loose["straight_through"] >= base["straight_through"] >= tight["straight_through"]
    assert loose["false_auto_approve"] >= base["false_auto_approve"]
    s = sweep(p, inv, ctx)
    assert s.straight_through.is_monotonic_increasing


def test_money_views_are_consistent(data):
    df = results_frame(Store(data / "r2p.db"))
    assert (df.proven_payable <= df.total + 0.01).all()
    assert (df.loc[df.status == "PASS", "overpayment_prevented"] == 0).all()
    sc = supplier_scorecard(df)
    assert sc.invoices.sum() == len(df)
    labels, src, dst, val = flow_links(df)
    assert abs(sum(v for s, v in zip(src, val) if s == 0) - df.total.sum()) < 1


def test_app_renders_without_errors():
    from streamlit.testing.v1 import AppTest

    at = AppTest.from_file(str(Path(__file__).resolve().parent.parent / "app.py"), default_timeout=300).run()
    assert not at.exception
    at.slider[0].set_value(10.0).run()
    assert not at.exception
