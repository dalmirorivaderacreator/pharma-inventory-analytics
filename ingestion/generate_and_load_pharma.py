#!/usr/bin/env python
"""Synthetic generator (deterministic, seed=42) of the stock/voucher circuit of a 5-pharmacy chain.

Simulates 365 days of operations day by day and loads the result into the `raw` schema
of `data/pharma_warehouse.duckdb`.

The simulation keeps three stock layers per (product, branch):
    S = real physical stock
    G = "ghost" stock (units the system believes it has but are not on the shelf)
    V = distortion from unclosed internal vouchers (-q at the invoicing branch, +q at the delivering one)
    theoretical_stock (what the seller sees) = S + G + V

Operational failures explicitly injected:
  * Critical zone (on-screen stock 1..3): ~35% of cart orders end as `rejected_no_stock`;
    in 70% of those rejections the theoretical stock is NOT adjusted to 0.
  * ~15% of vouchers stay `pending_close` (>48 h): invoicing branch at -q, delivering branch at +q.
  * ~3% of cross-branch sales are invoiced without issuing a voucher.
"""
from __future__ import annotations

import time
from collections import defaultdict
from datetime import date, datetime, timedelta
from pathlib import Path

import duckdb
import numpy as np
import pandas as pd

SEED = 42
ROOT = Path(__file__).resolve().parents[1]
DB_PATH = ROOT / "data" / "pharma_warehouse.duckdb"
SEED_BRANCHES = ROOT / "dbt_pharma" / "seeds" / "dim_branches.csv"

N_DAYS = 365
START = date(2025, 12, 6)  # first day; last day = 2026-12-05
AS_OF = datetime(2026, 12, 6)  # reference "now" of the dataset (START + 365 days)
N_PRODUCTS = 300
N_BRANCHES = 5

# Anomaly parameters
P_REJECT_CRITICAL_ZONE = 0.25
P_REJECT_OUTSIDE_ZONE = 0.04
P_CANCEL_CRITICAL_ZONE = 0.08
P_CANCEL_OUTSIDE_ZONE = 0.06
P_REJECT_NO_ADJUSTMENT = 0.70
P_VOUCHER_PENDING = 0.15
P_SALE_NO_VOUCHER = 0.03
VOUCHER_REGULARIZATION_DAYS = 45  # must match the dbt var `voucher_validity_days`
P_CART_QUERY = 0.75  # prob. that the seller queries another branch when out of stock

BASE_RATE = {"high": 0.46, "medium": 0.10, "low": 0.022}  # events/day/branch
ROP = {"high": 4, "medium": 1, "low": 0}
BRANCH_FACTOR = np.array([1.35, 1.0, 0.9, 0.85, 0.9])
DOW = [1.05, 1.0, 1.0, 1.0, 1.1, 0.95, 0.55]
HOURS = np.arange(8, 21)
HOUR_W = np.array([3, 6, 9, 9, 7, 5, 4, 5, 7, 9, 9, 6, 3], dtype=float)
HOUR_W /= HOUR_W.sum()

# (active_ingredient, type N=OTC/R=prescription/P=psychotropic, rotation, base price ARS, [(brand, laboratory)], [presentations])
CATALOG = [
    ("Paracetamol", "N", "high", 3200, [("Tafirol", "Sanofi"), ("Termofren", "Bagó"), ("Paracetamol Roemmers", "Roemmers")], ["500 mg x 20 tabs", "1 g x 16 tabs", "650 mg x 20 tabs"]),
    ("Ibuprofen", "N", "high", 4100, [("Ibupirac", "Pfizer"), ("Actron", "Bayer"), ("Ibu Evanol", "Roemmers")], ["400 mg x 20 tabs", "600 mg x 20 tabs", "400 mg x 10 caps"]),
    ("Dipyrone", "N", "high", 2900, [("Novalgina", "Sanofi"), ("Dipirona Bagó", "Bagó")], ["500 mg x 20 tabs", "1 g x 10 tabs", "500 mg x 10 tabs"]),
    ("Aspirin", "N", "high", 3500, [("Aspirina", "Bayer"), ("Cardioaspirina", "Bayer"), ("AAS Bagó", "Bagó")], ["500 mg x 20 tabs", "100 mg x 30 tabs", "100 mg x 60 tabs"]),
    ("Hyoscine Butylbromide", "N", "high", 4300, [("Buscapina", "Boehringer"), ("Buscapina Compositum", "Boehringer"), ("Butilescopolamina Bagó", "Bagó")], ["10 mg x 20 dragees", "10 mg x 10 dragees", "10 mg/ml x 6 amp"]),
    ("Omeprazole", "N", "high", 5200, [("Gastrimut", "Roemmers"), ("Omeprazol Bagó", "Bagó"), ("Ome Gador", "Gador")], ["20 mg x 28 caps", "40 mg x 14 caps", "20 mg x 14 caps"]),
    ("Losartan", "R", "high", 6100, [("Cozaar", "MSD"), ("Losacor", "Bagó"), ("Losartan Roemmers", "Roemmers")], ["50 mg x 30 tabs", "100 mg x 30 tabs", "25 mg x 30 tabs"]),
    ("Amlodipine", "R", "high", 5800, [("Norvasc", "Pfizer"), ("Amlodipina Bagó", "Bagó"), ("Amlodipina Roemmers", "Roemmers")], ["5 mg x 30 tabs", "10 mg x 30 tabs", "2.5 mg x 30 tabs"]),
    ("Atorvastatin", "R", "high", 9800, [("Lipitor", "Pfizer"), ("Atorvastatina Bagó", "Bagó"), ("Atroler", "Roemmers")], ["10 mg x 30 tabs", "20 mg x 30 tabs", "40 mg x 30 tabs"]),
    ("Metformin", "R", "high", 4700, [("Glucophage", "Merck"), ("Metformina Bagó", "Bagó"), ("Dabex", "Merck")], ["500 mg x 60 tabs", "850 mg x 60 tabs", "1000 mg x 30 tabs"]),
    ("Levothyroxine", "R", "high", 5400, [("Euthyrox", "Merck"), ("Levothroid", "Abbott"), ("Levotiroxina Roemmers", "Roemmers")], ["50 mcg x 50 tabs", "100 mcg x 50 tabs", "75 mcg x 50 tabs"]),
    ("Alprazolam", "P", "high", 5600, [("Alplax", "Roemmers"), ("Tranquinal", "Bagó"), ("Alprazolam Elea", "Elea")], ["0.5 mg x 30 tabs", "1 mg x 30 tabs", "0.25 mg x 30 tabs"]),
    ("Salbutamol", "R", "high", 6900, [("Ventolin", "GSK"), ("Salbutamol Bagó", "Bagó")], ["100 mcg aerosol 200 doses", "2 mg/5 ml syrup 120 ml"]),
    ("Diclofenac", "N", "medium", 3900, [("Voltaren", "Novartis"), ("Cataflam", "Novartis"), ("Diclofenac Bagó", "Bagó")], ["50 mg x 20 tabs", "75 mg x 10 tabs", "100 mg x 20 tabs"]),
    ("Naproxen", "N", "medium", 4400, [("Naprosyn", "Roche"), ("Naproxeno Bagó", "Bagó")], ["500 mg x 20 tabs", "550 mg x 10 tabs", "250 mg x 20 tabs"]),
    ("Amoxicillin", "R", "medium", 7200, [("Amoxidal", "Roemmers"), ("Flemoxin", "Astellas"), ("Amoxicilina Bagó", "Bagó")], ["500 mg x 21 caps", "875 mg x 14 tabs", "250 mg/5 ml susp"]),
    ("Amoxicillin + Clavulanic Acid", "R", "medium", 12500, [("Augmentin", "GSK"), ("Amoxidal Duo", "Roemmers"), ("Clavulin", "GSK")], ["875/125 mg x 14 tabs", "500/125 mg x 21 tabs", "400/57 mg susp"]),
    ("Azithromycin", "R", "medium", 8600, [("Zitromax", "Pfizer"), ("Azitromicina Bagó", "Bagó"), ("Azitrobac", "Elea")], ["500 mg x 3 tabs", "500 mg x 6 tabs", "200 mg/5 ml susp"]),
    ("Cephalexin", "R", "medium", 6300, [("Cefalexina Bagó", "Bagó"), ("Ceporex", "GSK")], ["500 mg x 16 caps", "1 g x 8 tabs", "250 mg/5 ml susp"]),
    ("Loratadine", "N", "medium", 3600, [("Clarityne", "Bayer"), ("Loratadina Roemmers", "Roemmers"), ("Loratadina Bagó", "Bagó")], ["10 mg x 10 tabs", "10 mg x 20 tabs", "5 mg/5 ml syrup"]),
    ("Cetirizine", "N", "medium", 4000, [("Zyrtec", "UCB"), ("Cetirizina Bagó", "Bagó")], ["10 mg x 10 tabs", "10 mg x 20 tabs", "drops 20 ml"]),
    ("Esomeprazole", "R", "medium", 9100, [("Nexium", "AstraZeneca"), ("Esomeprazol Bagó", "Bagó")], ["20 mg x 14 tabs", "40 mg x 28 tabs", "40 mg x 14 tabs"]),
    ("Pantoprazole", "R", "medium", 8300, [("Controloc", "Takeda"), ("Pantoprazol Bagó", "Bagó"), ("Pantoprazol Roemmers", "Roemmers")], ["40 mg x 14 tabs", "40 mg x 28 tabs", "20 mg x 14 tabs"]),
    ("Rosuvastatin", "R", "medium", 10400, [("Crestor", "AstraZeneca"), ("Rosuvastatina Bagó", "Bagó"), ("Rosuvastatina Roemmers", "Roemmers")], ["10 mg x 30 tabs", "20 mg x 30 tabs", "5 mg x 30 tabs"]),
    ("Bisoprolol", "R", "medium", 6600, [("Concor", "Merck"), ("Bisoprolol Bagó", "Bagó")], ["5 mg x 30 tabs", "2.5 mg x 30 tabs", "10 mg x 30 tabs"]),
    ("Atenolol", "R", "medium", 4200, [("Tenormin", "AstraZeneca"), ("Atenolol Bagó", "Bagó")], ["50 mg x 30 tabs", "100 mg x 30 tabs"]),
    ("Enalapril", "R", "medium", 4100, [("Renitec", "MSD"), ("Enalapril Bagó", "Bagó"), ("Lotrial", "Roemmers")], ["10 mg x 30 tabs", "20 mg x 30 tabs", "5 mg x 30 tabs"]),
    ("Clonazepam", "P", "medium", 6200, [("Rivotril", "Roche"), ("Clonagin", "Roemmers"), ("Clonazepam Bagó", "Bagó")], ["0.5 mg x 30 tabs", "2 mg x 30 tabs", "0.25 mg x 30 tabs"]),
    ("Bromazepam", "P", "medium", 5900, [("Lexotanil", "Roche"), ("Bromazepam Bagó", "Bagó")], ["3 mg x 30 tabs", "6 mg x 30 tabs"]),
    ("Zolpidem", "P", "medium", 7300, [("Ivadal", "Sanofi"), ("Zolpidem Bagó", "Bagó"), ("Dormonoct", "Roemmers")], ["10 mg x 20 tabs", "10 mg x 10 tabs"]),
    ("Tramadol", "P", "medium", 6800, [("Tramal", "Grünenthal"), ("Tramadol Bagó", "Bagó")], ["50 mg x 20 caps", "100 mg x 10 tabs", "100 mg/ml drops"]),
    ("Sertraline", "R", "medium", 8800, [("Zoloft", "Pfizer"), ("Sertralina Roemmers", "Roemmers"), ("Sertralina Bagó", "Bagó")], ["50 mg x 30 tabs", "100 mg x 30 tabs"]),
    ("Escitalopram", "R", "medium", 9500, [("Lexapro", "Lundbeck"), ("Escitalopram Bagó", "Bagó"), ("Escitalopram Roemmers", "Roemmers")], ["10 mg x 28 tabs", "20 mg x 28 tabs", "5 mg x 28 tabs"]),
    ("Montelukast", "R", "medium", 9900, [("Singulair", "MSD"), ("Montelukast Bagó", "Bagó")], ["10 mg x 30 tabs", "5 mg x 28 tabs", "4 mg x 28 sachets"]),
    ("Prednisone", "R", "medium", 3800, [("Meticorten", "Roemmers"), ("Prednisona Bagó", "Bagó"), ("Deltisona", "Bagó")], ["20 mg x 30 tabs", "5 mg x 30 tabs", "50 mg x 10 tabs"]),
    ("Acenocoumarol", "R", "medium", 4500, [("Sintrom", "Novartis"), ("Acenocumarol Roemmers", "Roemmers")], ["4 mg x 20 tabs", "1 mg x 20 tabs"]),
    ("Clopidogrel", "R", "medium", 8200, [("Plavix", "Sanofi"), ("Clopidogrel Bagó", "Bagó")], ["75 mg x 28 tabs", "75 mg x 14 tabs"]),
    ("Sildenafil", "R", "medium", 12800, [("Viagra", "Pfizer"), ("Sildenafil Bagó", "Bagó"), ("Sildenafil Roemmers", "Roemmers")], ["50 mg x 4 tabs", "100 mg x 4 tabs", "50 mg x 1 tabs"]),
    ("Tamsulosin", "R", "medium", 7700, [("Omnic", "Astellas"), ("Tamsulosina Bagó", "Bagó")], ["0.4 mg x 30 caps", "0.4 mg x 15 caps"]),
    ("Finasteride", "R", "medium", 7100, [("Propecia", "MSD"), ("Finasteride Bagó", "Bagó"), ("Finasteride Roemmers", "Roemmers")], ["1 mg x 28 tabs", "5 mg x 28 tabs"]),
    ("Levonorgestrel + Ethinylestradiol", "R", "medium", 6500, [("Microgynon", "Bayer"), ("Yasmin", "Bayer"), ("Eugyna", "Roemmers")], ["0.15/0.03 mg x 21 tabs", "3/0.03 mg x 21 tabs", "3/0.02 mg x 28 tabs"]),
    ("Vitamin C", "N", "medium", 4600, [("Redoxon", "Bayer"), ("Cebion", "Merck")], ["1 g x 10 tabs effervescent tabs", "1 g x 30 tabs effervescent tabs", "500 mg x 20 tabs"]),
    ("Benzydamine", "N", "medium", 5100, [("Tantum Verde", "Angelini"), ("Bencidamina Bagó", "Bagó")], ["0.15% solution 120 ml", "3 mg x 16 lozenges", "0.15% spray 30 ml"]),
    ("Ambroxol", "N", "medium", 3700, [("Mucosolvan", "Boehringer"), ("Ambroxol Bagó", "Bagó")], ["15 mg/5 ml syrup 120 ml", "30 mg x 20 tabs", "7.5 mg/ml drops"]),
    ("Desloratadine", "N", "low", 5300, [("Aerius", "MSD"), ("Desloratadina Bagó", "Bagó")], ["5 mg x 10 tabs", "5 mg x 20 tabs", "0.5 mg/ml syrup"]),
    ("Ciprofloxacin", "R", "low", 6400, [("Ciproxina", "Bayer"), ("Ciprofloxacina Roemmers", "Roemmers")], ["500 mg x 10 tabs", "250 mg x 14 tabs", "750 mg x 10 tabs"]),
    ("Simvastatin", "R", "low", 5600, [("Zocor", "MSD"), ("Simvastatina Bagó", "Bagó")], ["20 mg x 30 tabs", "10 mg x 30 tabs", "40 mg x 30 tabs"]),
    ("Carvedilol", "R", "low", 5900, [("Dilatrend", "Roche"), ("Carvedilol Roemmers", "Roemmers")], ["6.25 mg x 28 tabs", "25 mg x 28 tabs", "12.5 mg x 28 tabs"]),
    ("Furosemide", "R", "low", 3300, [("Lasix", "Sanofi"), ("Furosemida Bagó", "Bagó")], ["40 mg x 20 tabs", "20 mg/2 ml x 5 amp"]),
    ("Spironolactone", "R", "low", 4800, [("Aldactone", "Pfizer"), ("Espironolactona Bagó", "Bagó")], ["25 mg x 30 tabs", "100 mg x 30 tabs"]),
    ("Gliclazide", "R", "low", 5500, [("Diamicron", "Servier"), ("Gliclazida Bagó", "Bagó")], ["30 mg x 60 tabs", "60 mg x 30 tabs", "80 mg x 60 tabs"]),
    ("Lorazepam", "P", "low", 5200, [("Ativan", "Pfizer"), ("Lorazepam Roemmers", "Roemmers")], ["1 mg x 30 tabs", "2 mg x 30 tabs"]),
    ("Methylphenidate", "P", "low", 14500, [("Ritalin", "Novartis"), ("Concerta", "Janssen")], ["10 mg x 30 tabs", "18 mg x 30 tabs", "36 mg x 30 tabs"]),
    ("Fluoxetine", "R", "low", 5100, [("Prozac", "Lilly"), ("Fluoxetina Bagó", "Bagó")], ["20 mg x 28 caps", "20 mg x 14 caps"]),
    ("Quetiapine", "R", "low", 11200, [("Seroquel", "AstraZeneca"), ("Quetiapina Bagó", "Bagó")], ["25 mg x 30 tabs", "100 mg x 30 tabs", "200 mg x 30 tabs"]),
    ("Dexamethasone", "R", "low", 3900, [("Decadron", "MSD"), ("Dexametasona Bagó", "Bagó")], ["4 mg x 20 tabs", "8 mg/2 ml x 3 amp", "0.5 mg x 20 tabs"]),
    ("Ketorolac", "R", "low", 4300, [("Ketorolac Bagó", "Bagó"), ("Dolten", "Roemmers")], ["10 mg x 10 tabs", "30 mg/ml x 3 amp", "60 mg/2 ml x 1 amp"]),
    ("Meloxicam", "R", "low", 4500, [("Mobic", "Boehringer"), ("Meloxicam Bagó", "Bagó")], ["15 mg x 10 tabs", "7.5 mg x 20 tabs"]),
    ("Metoclopramide", "N", "low", 3100, [("Reliveran", "Roemmers"), ("Metoclopramida Bagó", "Bagó")], ["10 mg x 20 tabs", "4 mg/ml drops", "10 mg/2 ml x 3 amp"]),
    ("Domperidone", "N", "low", 4100, [("Motilium", "Janssen"), ("Domperidona Bagó", "Bagó")], ["10 mg x 30 tabs", "1 mg/ml susp"]),
    ("Tadalafil", "R", "low", 13900, [("Cialis", "Lilly"), ("Tadalafilo Bagó", "Bagó")], ["20 mg x 4 tabs", "5 mg x 28 tabs", "20 mg x 2 tabs"]),
    ("Fluconazole", "R", "low", 5800, [("Diflucan", "Pfizer"), ("Fluconazol Bagó", "Bagó")], ["150 mg x 1 caps", "150 mg x 2 caps", "50 mg x 10 caps"]),
    ("Ivermectin", "R", "low", 4200, [("Ivermectina Roemmers", "Roemmers"), ("Ivermectina Bagó", "Bagó")], ["6 mg x 4 tabs", "6 mg x 2 tabs", "6 mg x 10 tabs"]),
    ("Alendronate", "R", "low", 7400, [("Fosamax", "MSD"), ("Alendronato Bagó", "Bagó")], ["70 mg x 4 tabs", "10 mg x 28 tabs"]),
    ("Folic Acid", "N", "low", 3000, [("Acfol", "Gador"), ("Acido Folico Bagó", "Bagó")], ["5 mg x 30 tabs", "1 mg x 30 tabs"]),
    ("Levonorgestrel", "N", "low", 6900, [("Segurite", "Roemmers"), ("Levonorgestrel Bagó", "Bagó")], ["1.5 mg x 1 tabs", "0.75 mg x 2 tabs"]),
]


def build_products(rng: np.random.Generator) -> pd.DataFrame:
    """Pick 300 brand x presentation combinations, at least 2 per active ingredient (alternatives)."""
    pool: dict[int, list[tuple]] = {}
    for i, (mono, tipo, rot, precio, marcas, pres) in enumerate(CATALOG):
        combos = [(m, lab, p, j) for j, (m, lab) in enumerate(marcas) for p in pres]
        rng.shuffle(combos)
        pool[i] = combos
    chosen: list[tuple[int, tuple]] = []
    taken = {i: 0 for i in pool}
    for i in pool:  # 2 per active ingredient
        for _ in range(min(2, len(pool[i]))):
            chosen.append((i, pool[i][taken[i]]))
            taken[i] += 1
    while len(chosen) < N_PRODUCTS:  # round-robin until complete
        progressed = False
        for i in pool:
            if len(chosen) >= N_PRODUCTS:
                break
            if taken[i] < len(pool[i]):
                chosen.append((i, pool[i][taken[i]]))
                taken[i] += 1
                progressed = True
        if not progressed:
            break
    chosen.sort(key=lambda x: (x[0], x[1][3], x[1][2]))
    cods = rng.choice(np.arange(1_000_000, 9_999_999), size=len(chosen), replace=False)
    step_down = {"high": "medium", "medium": "low", "low": "low"}
    rows = []
    for (i, (marca, lab, pres, brand_idx)), cod in zip(chosen, cods):
        mono, tipo, rot, precio, _, _ = CATALOG[i]
        if brand_idx > 0 and rng.random() < 0.5:
            rot = step_down[rot]
        mono_raw = mono.upper() if rng.random() < 0.8 else mono.lower()
        if rng.random() < 0.10:  # typical manual-entry dirt (cleaned by staging)
            mono_raw = f"  {mono_raw}  "
        rows.append(
            {
                "product_code": int(cod),
                "brand_name": f"{marca} {pres}",
                "active_ingredient": mono_raw,
                "presentation": pres,
                "laboratory": lab,
                "unit_price": float(round(precio * rng.uniform(0.8, 1.6) / 10) * 10),
                "rotation_category": rot,
                "requires_prescription": tipo in ("R", "P"),
            }
        )
    return pd.DataFrame(rows)


def simulate(rng: np.random.Generator, prod: pd.DataFrame, transfer: np.ndarray) -> dict[str, pd.DataFrame]:
    P, B = len(prod), N_BRANCHES
    cods = prod["product_code"].to_numpy()
    rot = prod["rotation_category"].to_numpy()
    requiere = prod["requires_prescription"].to_numpy()

    lam = np.array([BASE_RATE[r] for r in rot])[:, None] * BRANCH_FACTOR[None, :] * rng.lognormal(0, 0.35, (P, B))
    t_alta, t_media, t_baja = rng.integers(8, 16, (P, B)), rng.integers(3, 7, (P, B)), rng.integers(1, 4, (P, B))
    target = np.where((rot == "high")[:, None], t_alta, np.where((rot == "medium")[:, None], t_media, t_baja))
    rop = np.array([ROP[r] for r in rot])[:, None] * np.ones((1, B), dtype=int)

    S = np.minimum(target, rng.integers(0, target + 1))
    G = np.zeros((P, B), dtype=int)
    V = np.zeros((P, B), dtype=int)
    fix: dict[int, list] = defaultdict(list)  # physical count that wipes out ghost stock
    ends: dict[int, list] = defaultdict(list)  # end of a voucher distortion
    for p, b in zip(*np.nonzero(rng.random((P, B)) < 0.02)):
        G[p, b] = rng.integers(1, 3)
        fix[int(rng.integers(3, 120))].append((int(p), int(b)))

    start_np = np.datetime64(START, "D")
    as_of_np = np.datetime64(AS_OF, "s")
    stock_history = np.empty((N_DAYS, P, B), dtype=np.int16)
    own_parts, orders, cross, vouchers = [], [], [], []

    for di in range(N_DAYS):
        day = START + timedelta(days=di)
        day_s = np.datetime64(day, "s")
        for p, b in fix.pop(di, []):
            G[p, b] = 0
        for p, a, b, q in ends.pop(di, []):
            V[p, b] -= q
            V[p, a] += q

        # replenishment
        arrive = (S <= rop) & (rng.random((P, B)) < 0.15)
        S = np.where(arrive, np.maximum(S, target), S)
        # undeclared shrinkage -> ghost stock
        for p, b in zip(*np.nonzero((rng.random((P, B)) < 0.0007) & (S > 0))):
            S[p, b] -= 1
            G[p, b] += 1
            fix[di + int(rng.integers(20, 120))].append((int(p), int(b)))

        # daily demand
        E = rng.poisson(lam * DOW[day.weekday()]).ravel()
        n = int(E.sum())
        if n:
            idx = np.repeat(np.arange(P * B), E)
            qty = rng.choice([1, 2, 3], size=n, p=[0.85, 0.12, 0.03])
            cs = np.cumsum(qty)
            starts = np.cumsum(E) - E
            base = np.zeros(P * B, dtype=np.int64)
            nz = E > 0
            base[nz] = (cs - qty)[starts[nz]]
            ful = (cs - np.repeat(base, E)) <= S.ravel()[idx]
            secs = (rng.choice(HOURS, size=n, p=HOUR_W) * 3600 + rng.integers(0, 3600, n)).astype("timedelta64[s]")
            ts = day_s + secs
            pp, bb = idx // B, idx % B

            anul = rng.random(n) < 0.015
            no_rx = requiere[pp] & (rng.random(n) < 0.005)
            invoiced = ful & ~anul & ~no_rx
            consumo = np.bincount(idx[invoiced], weights=qty[invoiced], minlength=P * B).reshape(P, B).astype(int)
            S = S - consumo

            has_rx = np.where(requiere[pp], ~no_rx, rng.random(n) < 0.08)
            tipo = np.where(rng.random(n) < np.where(requiere[pp], 0.75, 0.45), "health_insurance", "private")
            own_parts.append(
                pd.DataFrame(
                    {
                        "ticket_ts": ts[ful],
                        "branch_id": bb[ful] + 1,
                        "product_code": cods[pp[ful]],
                        "quantity": qty[ful],
                        "sale_type": tipo[ful],
                        "has_prescription": has_rx[ful],
                        "is_pickup_other_branch": False,
                        "pickup_branch_id": pd.array([pd.NA] * int(ful.sum()), dtype="Int64"),
                        "status": np.where(invoiced[ful], "invoiced", "voided"),
                        "tkey": -1,
                    }
                )
            )

            # stock-outs -> query other branches (internal order cart)
            unmet = np.nonzero(~ful & (rng.random(n) < P_CART_QUERY))[0]
            for j in unmet[np.argsort(ts[unmet])]:
                p, a, q, t = int(pp[j]), int(bb[j]), int(qty[j]), ts[j]
                trow = S[p] + G[p] + V[p]
                cand = [x for x in range(B) if x != a and trow[x] >= q]
                if not cand:
                    continue
                w = np.array([1.0 / transfer[a, x] for x in cand])
                bs = int(rng.choice(cand, p=w / w.sum()))
                pantalla = int(trow[bs])
                zone = 1 <= pantalla <= 3
                p_rej = P_REJECT_CRITICAL_ZONE if zone else P_REJECT_OUTSIDE_ZONE
                p_can = P_CANCEL_CRITICAL_ZONE if zone else P_CANCEL_OUTSIDE_ZONE
                u = rng.random()
                if S[p, bs] < q:
                    status = "rejected_no_stock"  # the physical stock does not exist (natural ghost)
                elif u < p_rej:
                    status = "rejected_no_stock"
                    G[p, bs] += S[p, bs]  # the boxes "exist" only in the system
                    S[p, bs] = 0
                elif u < p_rej + p_can:
                    status = "cancelled_timeout"
                else:
                    status = "accepted"
                if status == "cancelled_timeout":
                    espera = rng.uniform(12, 25)
                elif status == "rejected_no_stock":
                    espera = min(14.0, rng.gamma(2.5, 2.0) + 2)
                else:
                    espera = min(14.0, rng.gamma(2.5, 1.6) + 1)
                t_resp = t + np.timedelta64(int(espera * 60), "s")
                pk = len(orders)
                orders.append((pk, t, a + 1, bs + 1, int(cods[p]), q, pantalla, t_resp, status))

                if status == "rejected_no_stock":
                    if rng.random() < P_REJECT_NO_ADJUSTMENT:
                        fix[di + int(rng.integers(8, 60))].append((p, bs))  # corrected late (or never within the window)
                    else:
                        G[p, bs] = 0  # the seller did adjust to 0
                elif status == "accepted":
                    S[p, bs] -= q
                    t_tk = t_resp + np.timedelta64(int(rng.integers(60, 360)), "s")
                    req = bool(requiere[p])
                    tk = len(cross)
                    cross.append(
                        {
                            "ticket_ts": t_tk,
                            "branch_id": a + 1,
                            "product_code": int(cods[p]),
                            "quantity": q,
                            "sale_type": "health_insurance" if rng.random() < (0.75 if req else 0.45) else "private",
                            "has_prescription": True if req else bool(rng.random() < 0.08),
                            "is_pickup_other_branch": True,
                            "pickup_branch_id": bs + 1,
                            "status": "invoiced",
                            "tkey": tk,
                        }
                    )
                    if rng.random() < P_SALE_NO_VOUCHER:
                        end_day = di + int(rng.integers(3, 21))
                    else:
                        emis = t_tk + np.timedelta64(int(rng.integers(60, 420)), "s")
                        cierre = None
                        if rng.random() < P_VOUCHER_PENDING:
                            end_day = di + VOUCHER_REGULARIZATION_DAYS
                        else:
                            cand_close = emis + np.timedelta64(int(np.clip(rng.lognormal(1.4, 0.9), 0.3, 50) * 3600), "s")
                            if cand_close < as_of_np:
                                cierre = cand_close
                                end_day = int((cierre.astype("datetime64[D]") - start_np).astype(int))
                            else:
                                end_day = di + VOUCHER_REGULARIZATION_DAYS
                        vouchers.append((pk, tk, emis, cierre, bs + 1, a + 1, int(cods[p]), q))
                    if end_day > di:
                        V[p, bs] += q
                        V[p, a] -= q
                        ends[end_day].append((p, a, bs, q))

        stock_history[di] = S + G + V

    # ---- DataFrames ----
    own = pd.concat(own_parts, ignore_index=True)
    crossdf = pd.DataFrame(cross)
    tickets = pd.concat([own, crossdf], ignore_index=True).sort_values(["ticket_ts", "branch_id", "product_code"], kind="stable").reset_index(drop=True)
    tickets["ticket_id"] = [f"TK{i + 1:07d}" for i in range(len(tickets))]
    tk_map = dict(zip(tickets.loc[tickets.tkey >= 0, "tkey"], tickets.loc[tickets.tkey >= 0, "ticket_id"]))
    sales = tickets.drop(columns="tkey")[
        ["ticket_id", "ticket_ts", "branch_id", "product_code", "quantity", "sale_type", "has_prescription", "is_pickup_other_branch", "pickup_branch_id", "status"]
    ]

    ped = pd.DataFrame(
        orders,
        columns=["pk", "requested_at", "requesting_branch", "supplying_branch", "product_code", "quantity_ordered", "on_screen_theoretical_stock", "responded_at", "status"],
    ).sort_values(["requested_at", "requesting_branch"], kind="stable").reset_index(drop=True)
    ped["order_id"] = [f"PC{i + 1:07d}" for i in range(len(ped))]
    pk_map = dict(zip(ped["pk"], ped["order_id"]))
    carrito = ped.drop(columns="pk")[
        ["order_id", "requested_at", "requesting_branch", "supplying_branch", "product_code", "quantity_ordered", "on_screen_theoretical_stock", "responded_at", "status"]
    ]

    vdf = pd.DataFrame(vouchers, columns=["pk", "tk", "issued_at", "closed_at", "delivering_branch", "invoicing_branch", "product_code", "quantity"])
    vdf = vdf.sort_values("issued_at", kind="stable").reset_index(drop=True)
    vdf["voucher_id"] = [f"VL{i + 1:07d}" for i in range(len(vdf))]
    vdf["cart_order_id"] = vdf["pk"].map(pk_map)
    vdf["sale_ticket_id"] = vdf["tk"].map(tk_map)
    vdf["voucher_status"] = np.where(vdf["closed_at"].isna(), "pending_close", "closed")
    vouchers_df = vdf[["voucher_id", "cart_order_id", "sale_ticket_id", "issued_at", "closed_at", "delivering_branch", "invoicing_branch", "product_code", "quantity", "voucher_status"]]

    fechas = pd.to_datetime([START + timedelta(days=i) for i in range(N_DAYS)]).date
    stock = pd.DataFrame(
        {
            "snapshot_date": np.repeat(fechas, P * B),
            "branch_id": np.tile(np.tile(np.arange(1, B + 1), P), N_DAYS),
            "product_code": np.tile(np.repeat(cods, B), N_DAYS),
            "theoretical_stock": stock_history.reshape(-1).astype(int),
        }
    )
    return {"counter_sales": sales, "cart_orders": carrito, "internal_vouchers": vouchers_df, "daily_branch_stock": stock}


def main() -> None:
    t0 = time.time()
    rng = np.random.default_rng(SEED)
    branch_df = pd.read_csv(SEED_BRANCHES)
    transfer = branch_df[[f"transfer_min_b{i}" for i in range(1, N_BRANCHES + 1)]].to_numpy(dtype=float)
    np.fill_diagonal(transfer, 1.0)

    prod = build_products(rng)
    tables = simulate(rng, prod, transfer)
    tables["product_master"] = prod

    DB_PATH.parent.mkdir(parents=True, exist_ok=True)
    con = duckdb.connect(str(DB_PATH))
    con.execute("create schema if not exists raw")
    for name_, df in tables.items():
        con.register("_df", df)
        con.execute(f"create or replace table raw.{name_} as select * from _df")
        con.unregister("_df")

    # ---- summary / validation of injected anomalies ----
    q = lambda s: con.execute(s).fetchone()
    print(f"DB: {DB_PATH}")
    for name_ in tables:
        print(f"  raw.{name_:<26} {q(f'select count(*) from raw.{name_}')[0]:>9,} rows")
    zc = q("select count(*), avg((status='rejected_no_stock')::int) from raw.cart_orders where on_screen_theoretical_stock between 1 and 3")
    vp = q("select avg((voucher_status='pending_close')::int) from raw.internal_vouchers")
    print(f"  critical zone: {zc[0]:,} orders, {zc[1]:.1%} rejected_no_stock (target ~35%)")
    print(f"  vouchers pending_close: {vp[0]:.1%} (target ~15%)")
    print(f"  tickets: {q('select count(*) from raw.counter_sales')[0]:,} | done in {time.time() - t0:.1f}s")
    con.close()


if __name__ == "__main__":
    main()
