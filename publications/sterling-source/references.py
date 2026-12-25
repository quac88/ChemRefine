"""Published observables. Coefficients refer to native, matched calculation IDs."""

from __future__ import annotations

NOTES = {
    "C1": (
        "Amine redox sheet, rows 3\u201326. Reduction uses E(neutral) minus E(anion). "
        "Compare individual gaps before aggregating absolute errors over eight "
        "molecules."
    ),
    "C2": (
        "Spin Heme, rows 2\u20137. The reported gap column uses the opposite sign. "
        "Recalculate positive excited-minus-quintet differences from the raw "
        "energies."
    ),
    "C3": (
        "Spin Benzophenone, rows 10\u201312. The spreadsheet has no unambiguous step 5 "
        "singlet energy. Report the new vertical gap without assigning a "
        "literature value."
    ),
    "C4": (
        "Transition State, rows 2\u20133. The two archived stationary points differ by "
        "0.92246 kcal/mol in G. The workflow may converge directly to the good "
        "saddle."
    ),
    "C5": (
        "Conformer Sampling, block 6. Match frame 0 by identity. The workbook "
        "contains six energy blocks and the deposited YAML has five stages. Check "
        "the assignment before interpreting the last block."
    ),
    "C6": (
        "Microsolvation, rows 2\u201333. Each reported increment subtracts one isolated"
        " water. The first sign change is at water 8. Later increments need not be"
        " positive."
    ),
    "C7": (
        "Table S3. Scratch and MACE-OFF fits use the same seed within a set. The "
        "pilots test the machinery. Historical split membership, fitted weights "
        "and MD histories are not deposited."
    ),
    "J1": (
        "Wang SI, rows 29, 36 and 37. The 19.7 kcal/mol comparison uses polar "
        "conformer B. Keep the 19.6 kcal/mol conformer distinct. Check spin "
        "expectation values before projection."
    ),
    "J2": (
        "Wang SI, K43, K46, K65 and K68. Use the individual reaction columns. The "
        "H shift is 13.331 in the workbook and 13.4 in the article."
    ),
    "J3": (
        "Pal Fig. 5B and SI pp. S49\u201350. Energies use one common open-shell "
        "reference. Restricted carbene and concerted solutions are unstable "
        "controls."
    ),
    "J4": (
        "Pal Fig. 7 and pp. S49\u201353. The reduction offset is 4.44 + 0.241 V. Check "
        "the tabulated sextet capture saddle separately from the article's 5.2 "
        "kcal/mol estimate."
    ),
    "J5": (
        "Pal Fig. S8 and p. S49. Compare signed spectra for the two enantiomers "
        "after a \u22120.40 eV shift and 0.20 eV Gaussian FWHM. No digitized "
        "experimental curve was supplied."
    ),
    "J6": (
        "Kvasovs SI pp. S82\u2013S86. Both routes start at B-1. Include displaced MeCN,"
        " keep N2 at 1 atm and use 1 M for the other species."
    ),
    "H3": (
        "Fernando and Sterling SI p. S-5. Barriers reference H + H2 at 100 Å. "
        "Check total correlated energies. An SCF energy alone is insufficient for "
        "CASSCF or CCSDT."
    ),
    "EDA": (
        "The BF3 example uses independently rebuilt starting structures. Verify "
        "the DFT stationary points before interpreting the barrier decomposition."
    ),
}


def records():
    result = {k: {"note": v, "quantities": []} for k, v in NOTES.items()}

    def add(k, label, ref, *terms, unit="kcal/mol", offset=0.0, source=None):
        q = {"name": label, "unit": unit, "reference": ref, "offset": offset, "terms": list(terms)}
        if source:
            q["source"] = source
        result[k]["quantities"].append(q)

    # eV data from the supplementary workbook. Keep the two methods separate.
    dma = [
        (-1.32155143, 7.19895509, -0.80512527, 7.30981854),
        (-1.55136858, 8.49672130, -1.01251694, 8.59354325),
        (-1.29509929, 6.71382720, -0.87513514, 6.78227251),
        (-1.23164980, 7.78911913, -0.65537372, 7.91490336),
        (-1.48057988, 7.89176730, -0.93753325, 7.97723369),
        (-1.27177251, 7.68861085, -0.72193769, 7.80394800),
        (-1.70870287, 9.43387660, -0.75388432, 9.51830135),
        (0.34300776, 7.95636506, 0.48143866, 8.10489550),
    ]
    for i, data in enumerate(dma):
        for j, (method, pair) in enumerate([("UMA", data[:2]), ("DFT", data[2:])]):
            key = f"c1-panel-{i}"
            for direction, v, high, low in [
                ("reduction", pair[0], 2, 1),
                ("oxidation", pair[1], 3, 2),
            ]:
                add(
                    "C1",
                    f"Panel {i + 1} {method} {direction}",
                    v,
                    (key, f"e{high + 3 * j}", 1),
                    (key, f"e{low + 3 * j}", -1),
                    unit="eV",
                )
    add(
        "C1",
        "DFT-only DMA electron affinity",
        dma[0][2],
        ("c1-dft", "e2", 1),
        ("c1-dft", "e1", -1),
        unit="eV",
    )
    add(
        "C1",
        "DFT-only DMA ionization energy",
        dma[0][3],
        ("c1-dft", "e3", 1),
        ("c1-dft", "e2", -1),
        unit="eV",
    )
    for method, first, gaps in [
        ("DFT", 2, [6.423248, 17.530618]),
        ("UMA", 5, [3.613836, 2.503149]),
    ]:
        for i, spin in enumerate(["Triplet", "Singlet"], start=1):
            add(
                "C2",
                method + " " + spin.lower() + " gap",
                gaps[i - 1],
                ("c2-heme", "e" + str(first + i), 1),
                ("c2-heme", "e" + str(first), -1),
            )
            if method == "DFT":
                add(
                    "C2",
                    "Fixed " + spin.lower() + " gap",
                    gaps[i - 1],
                    ("c2-dft", "e" + str(i + 1), 1),
                    ("c2-dft", "e1", -1),
                )
    add(
        "C3",
        "Triplet electronic energy",
        -576.986181782524,
        ("c3-benzophenone", "e6", 1),
        unit="Eh",
    )
    add(
        "C3",
        "Vertical triplet minus singlet",
        None,
        ("c3-benzophenone", "e6", 1),
        ("c3-benzophenone", "e5", -1),
        unit="eV",
    )
    add("C4", "Verified saddle, lowest G", -667.48597859, ("c4-click", "saddle", 1), unit="Eh")
    add("C5", "Initial winner rank in block 6", 11, ("c5-double-hybrid", "rank0", 1), unit="rank")
    add(
        "C5", "Initial winner relative energy in block 6", 2.240995, ("c5-double-hybrid", "rel0", 1)
    )
    add("C6", "Isolated water", -76.36829509, ("c6-water", "g0", 1), unit="Eh")
    # Full hydration profile is stored as individual increments. Never rank
    # electronic energies that differ by whole water molecules.
    hydrations = [
        -4.60628629,
        -3.86659123,
        -5.91161169,
        -5.53814343,
        -2.77511463,
        -6.4285536,
        -3.2646846,
        0.10749857,
        -5.34553582,
        -7.76702402,
        0.96712942,
        -8.49287623,
        -0.09486681,
        -3.89553822,
        -7.82681936,
        -9.80172823,
        7.73626981,
        -13.3643039,
        -0.58631931,
        -8.85521875,
        0.08655859,
        -6.67187649,
        -4.04811076,
        -4.45666304,
        -7.68293782,
        -10.92104741,
        -11.18950831,
        6.03664285,
        -1.1157361,
        -19.33479476,
    ]
    for i, v in enumerate(hydrations, 1):
        add(
            "C6",
            f"Water {i} increment",
            v,
            ("c6-shells", f"g{i}", 1),
            ("c6-shells", f"g{i - 1}", -1),
            ("c6-water", "g0", -1),
        )
    result["C7"]["splits"] = {
        "equilibrium": [362, 40, 45],
        "nms": [320, 35, 40],
        "mixed": [569, 63, 158],
    }
    result["C7"]["published_test_rmse"] = {
        "columns": ["energy", "forces"],
        "as_printed_units": ["eV", "eV/Å"],
        "equilibrium": {"scratch": [1.8, 3.7], "tune": [1.1, 2.7]},
        "nms": {"scratch": [23.1, 140.5], "tune": [5.4, 65.8]},
        "mixed": {"scratch": [9.3, 96.8], "tune": [4.3, 53.3]},
    }

    def reaction(k, label, ref, positive, negative):
        terms = [(key, "composite", 1) for key in positive.split()] + [
            (key, "composite", -1) for key in negative.split()
        ]
        add(k, label, ref, *terms)

    for label, job, goal in [
        ("Hydrogen atom transfer", "hat", 14.969836),
        ("Polar A", "polar", 19.603605),
        ("Polar B", "polar-b", 19.736807),
        ("Polar C", "polar-c", 20.960680),
    ]:
        reaction("J1", label, goal, "j1-" + job, "j1-carbene-me j1-phsh")
    reaction("J1", "HAT minus polar B", -4.766971, "j1-hat", "j1-polar-b")
    add("J1", "Thiophenol single point", -630.666784575101, ("j1-phsh", "e2", 1), unit="Eh")
    reaction("J2", "H addition", 11.941972, "j2-attack-h", "j2-carbene-h j2-allyl")
    reaction("J2", "Me addition", 22.373390, "j2-attack-me", "j1-carbene-me j2-allyl")
    reaction("J2", "H ylide rearrangement", 13.331245, "j2-shift-h", "j2-ylide-h")
    reaction("J2", "Me ylide rearrangement", 14.202552, "j2-shift-me", "j2-ylide-me")
    reaction("J3", "Triplet carbene gap", 7.5, "j3-carbene-t", "j3-carbene")
    for title, job, val in [
        ("Radical addition", "addition", 15.8),
        ("Restricted control", "concert", 17.7),
        ("Rebound TS from reactants", "rebound", 4.1),
        ("Radical intermediate", "radical", -1.2),
    ]:
        reaction("J3", title, val, "j3-" + job, "j3-carbene j3-styrene")
    reaction("J4", "Halogen transfer", 18.1, "j4-xat", "j4-heme-5 j4-dibromide")
    reaction(
        "J4", "Sextet capture from separated reactants", None, "j4-capture", "j4-radical j4-heme-5"
    )
    for label, ox, red, value in [
        ("Fe bromide", "bromide-iii-4", "bromide-5", -1.33),
        ("Fe alkyl", "alkyl-iii-2", "alkyl-1", -1.83),
    ]:
        add(
            "J4",
            label + " reduction",
            value,
            ("j4-" + ox, "composite", 1),
            ("j4-" + red, "composite", -1),
            unit="V vs SCE",
            offset=-4.681,
        )
    result["J4"]["set_model"] = {
        "BDE": 52.4,
        "deltaG": 19.7,
        "interaction": 0.0,
        "lambda": [16.1, 30.0],
        "reported_range": [20.0, 24.0],
        "unit": "kcal/mol",
    }
    result["J5"]["spectrum"] = {"roots": 10, "tda": False, "shift_eV": -0.40, "fwhm_eV": 0.20}
    add(
        "J6",
        "Acetonitrile solution single point",
        -132.866554778586,
        ("j6-mecn", "e2", 1),
        unit="Eh",
    )
    add("J6", "N2 gas single point", -109.599444177827, ("j6-n2", "e3", 1), unit="Eh")
    reaction("J6", "Hydrometalation first", 26.622756, "j6-bts-2", "j6-b-1 j6-propene")
    reaction("J6", "Carbene first", 11.525751, "j6-bts-5 j6-mecn", "j6-b-1 j6-mda")
    reaction(
        "J6",
        "Carbene first, tighter geometry sensitivity",
        11.525751,
        "j6-bts-5-tight j6-mecn",
        "j6-b-1 j6-mda",
    )
    reaction("J6", "Alkene coordination", 1.214629, "j6-b-2", "j6-b-1 j6-propene")
    reaction("J6", "Hydrometalation from B-2", 25.408127, "j6-bts-2", "j6-b-2")
    reaction("J6", "N2 loss from B-4", 6.226351, "j6-bts-4", "j6-b-4")
    reaction("J6", "MDA substitution", 6.832587, "j6-b-5 j6-mecn", "j6-b-1 j6-mda")
    reaction("J6", "N2 loss from B-5", 4.693165, "j6-bts-5", "j6-b-5")
    reaction("J6", "Hydrometalation from B-7", 3.721505, "j6-bts-7", "j6-b-7")
    reaction(
        "J6", "Overall conversion to C-1", None, "j6-c-1 j6-mecn j6-n2", "j6-b-1 j6-propene j6-mda"
    )
    reaction("J6", "D-1 with TFE", 41.652220, "j6-dts-1", "j6-d-1 j6-tfe")
    add(
        "H3",
        "CASSCF(3,3) barrier",
        71.66,
        ("h3-pyscf", "point2", 1),
        ("h3-pyscf", "point0", -1),
        unit="kJ/mol",
    )
    add("H3", "Doublet saddle energy", -1.624132, ("h3-pyscf", "point2", 1), unit="Eh")
    add("H3", "Doublet asymptote", -1.651423, ("h3-pyscf", "point0", 1), unit="Eh")
    result["H3"]["qchem_kjmol"] = {"CASSCF(3,3)": 71.66, "wB97M-V": 36.26, "CCSDT": 40.55}
    result["EDA"]["components"] = [
        "frozen",
        "polarization",
        "charge transfer",
        "confinement (G only)",
    ]
    return result
