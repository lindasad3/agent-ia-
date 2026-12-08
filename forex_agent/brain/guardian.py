"""Le gardien : pilote chaque position ouverte et adapte le SL et le TP en plein trade, selon le gain ET le marché.

Ce que ferait un trader qui regarde son écran, à chaque cycle (bougies clôturées uniquement) :

Lecture du marché
  * le dernier creux (achat) / sommet (vente) est cassé par une bougie franche -> le scénario est mort : sortie ;
  * grosse bougie contraire, ou mèche sous le creux -> stop resserré juste derrière la bougie ;
  * nouveau creux plus haut confirmé depuis l'entrée -> le stop monte sous ce creux (l'escalier) ;
  * marché nerveux -> on laisse respirer (protection plus tard, plus large) ; calme -> on protège plus tôt ;
  * le mouvement accélère près de l'objectif -> objectif repoussé (gros et moyens gains) ;
  * le mouvement faiblit -> objectif rapproché ; obstacle solide avant l'objectif -> objectif placé devant ;
  * le trade n'avance pas -> risque réduit de moitié, puis sortie ;
  * le fondamental (dollar, humeur) se retourne contre la position -> protection renforcée ;
  * le cerveau détecte un signal inverse -> gain encaissé, ou risque restant divisé par deux.
Lecture du gain
  * plus de perte possible dès +0,5 R ; garde au moins 50 % du meilleur gain ; encaisse si le gain s'essouffle.
Horloge et calendrier
  * petits gains clôturés en fin de session ; petits et moyens jamais gardés le week-end ;
  * grosse annonce imminente : petits gains encaissés, stop resserré sur le reste.

Règles absolues : le stop n'est jamais élargi ni redescendu ; les positions externes ne sont jamais touchées.
"""
from __future__ import annotations

import time
from dataclasses import dataclass, field
from datetime import datetime

import pandas as pd

from .market_read import TF_MINUTES, TF_RANK, WATCH_TF, MarketRead, ReadConfig, obstacles, read_market
from .present import FAMILIES, in_window


@dataclass
class GuardianConfig:
    be_trigger_r: float = 0.5       # seuil de peur : à +0,5 R le trade ne peut plus perdre
    be_trigger_calm: float = 0.4    # marché calme : protégé plus tôt
    be_trigger_nervous: float = 0.7  # marché nerveux : on laisse respirer
    be_trigger_macro: float = 0.3   # fondamental retourné contre la position : protégé très tôt
    be_lock_r: float = 0.05
    keep_frac: float = 0.5          # garde au moins 50 % du meilleur gain atteint
    keep_frac_calm: float = 0.6
    keep_frac_nervous: float = 0.4
    keep_from_peak_r: float = 0.8   # ... dès que le meilleur gain dépasse 0,8 R
    fade_drop_r: float = 0.6        # encaisse si le gain retombe de 0,6 R depuis son sommet
    fade_min_peak_r: float = 0.8
    extend_zone_r: float = 0.25     # près de l'objectif : fenêtre pour décider de repousser
    extend_step_r: float = 1.0
    extend_momentum_atr: float = 1.0  # repousser seulement si le mouvement accélère (>= 1 ATR sur 3 bougies)
    max_extensions: int = 2         # gros gains
    max_ext_moyen: int = 1          # gains moyens
    fade_momentum_atr: float = 0.8  # le mouvement faiblit : >= 0,8 ATR contre nous sur 3 bougies
    pull_keep_r: float = 0.5        # objectif rapproché à (gain actuel + 0,5 R)
    obstacle_min_r: float = 0.8     # un obstacle ne raccourcit l'objectif que s'il reste >= 0,8 R
    stop_buffer_atr: float = 0.25   # marge derrière un creux / une bougie (en volatilité)
    min_gap_atr: float = 0.2        # jamais de stop collé au prix
    min_move_r: float = 0.05        # ne modifie le stop que s'il gagne au moins 0,05 R
    stall_bars: dict = field(default_factory=lambda: {"petit": 8, "moyen": 12, "grand": 20})
    stall_tighten_r: float = -0.5   # le trade n'avance pas : risque réduit de moitié
    stall_close_below_r: float = 0.3  # ... puis, après 2x ce délai, sortie s'il gagne moins de 0,3 R
    macro_against: float = -0.6     # inclinaison fondamentale nettement contraire
    opposite_min_score: float = 60.0
    opposite_take_r: float = 0.2    # signal inverse : encaisse si le trade gagne déjà >= 0,2 R
    friday_close_hour_utc: int = 20  # vendredi à partir de 20 h 45 UTC : petits et moyens clôturés
    friday_close_minute: int = 45
    news_lock_r: float = 0.2        # annonce imminente : si le trade gagne déjà >= 0,2 R, on protège


def _aware(x) -> datetime | None:
    if not x:
        return None
    t = pd.Timestamp(x)
    return (t.tz_localize("UTC") if t.tzinfo is None else t.tz_convert("UTC")).to_pydatetime()


class Guardian:
    """`event` : fonction (catégorie, message, level, data, notify)."""

    def __init__(self, broker, store, calendar, cfg: GuardianConfig | None = None, event=None,
                 read_cfg: ReadConfig | None = None):
        self.broker, self.store, self.calendar = broker, store, calendar
        self.cfg = cfg or GuardianConfig()
        self.read_cfg = read_cfg or ReadConfig()
        self.event = event or (lambda *a, **k: None)
        self.state: dict[str, dict] = store.get("guardian") or {}
        self.reads: dict[int, MarketRead] = {}      # dernière lecture par ticket (tableau de bord)
        self._fail_at: dict[int, float] = {}
        self._warned: set[tuple[str, str]] = set()  # lectures ratées déjà signalées

    def _save(self) -> None:
        self.store.set("guardian", self.state)

    @staticmethod
    def _family(t: dict) -> str:
        an = t.get("analysis") or {}
        fam = an.get("family") if isinstance(an, dict) else None
        return fam if fam in FAMILIES else ("grand" if (t.get("trail") or 0) > 0 else "moyen")

    def manage(self, open_trades: list[dict], positions: dict[int, object], now: datetime,
               macro=None, opposite: dict | None = None) -> None:
        """`macro` : MacroView du cycle ; `opposite` : {symbole: [idées fraîches du cerveau]} (signaux inverses)."""
        dirty = False
        for t in open_trades:
            if (t.get("source") or "agent") != "agent":
                continue  # ordre externe : jamais touché
            p = positions.get(t["ticket"])
            if p is None:
                continue
            try:
                if self._manage_one(t, p, now, macro, opposite or {}):
                    dirty = True
            except Exception as e:  # noqa: BLE001 - un trade en erreur ne bloque pas les autres
                self.event("gestion", f"{t['symbol']} #{t['ticket']} gardien en erreur : {e}", "warning")
        alive = {str(t["ticket"]) for t in open_trades}
        for k in [k for k in self.state if k not in alive]:
            self.state.pop(k, None)
            dirty = True
        self.reads = {k: v for k, v in self.reads.items() if str(k) in alive}
        if dirty:
            self._save()

    # ---------- lecture du marché ----------
    def _read(self, t: dict, p, st: dict) -> MarketRead | None:
        wtf = WATCH_TF.get(t.get("timeframe") or "H1", "M15")
        try:
            bars = self.broker.bars(p.symbol, wtf, 150)
            r = read_market(bars, p.direction, t.get("open_time") or p.open_time, wtf, st.get("atr0"), self.read_cfg)
        except Exception as e:  # noqa: BLE001 - lecture impossible : le gardien garde ses protections par le gain
            self._read_failed(t, f"lecture du marché impossible ({e})")
            return None
        if r is not None:
            st.setdefault("atr0", r.atr0)
        return r

    def _obstacles(self, t: dict, p, price: float) -> tuple[list[float], float] | None:
        try:
            bars = self.broker.bars(p.symbol, t.get("timeframe") or "H1", 300)
            return obstacles(bars, p.direction, price, p.tp, self.read_cfg)
        except Exception as e:  # noqa: BLE001 - sans obstacles lisibles, l'objectif reste où il est
            self._read_failed(t, f"obstacles illisibles ({e})")
            return None

    def _read_failed(self, t: dict, why: str) -> None:
        """Une lecture ratée ne coupe jamais la gestion : on le signale (une fois par trade et par raison)."""
        key = (str(t["ticket"]), why.split(" (")[0])
        if key not in self._warned:
            self._warned.add(key)
            self.event("gestion", f"{t['symbol']} #{t['ticket']} {why} : protections par le gain seulement", "warning")

    def _opposite(self, t: dict, p, opposite: dict, st: dict) -> dict | None:
        rank = TF_RANK.get(t.get("timeframe") or "H1", 3)
        for o in opposite.get(p.symbol, []):
            if (o.get("direction") != p.direction and TF_RANK.get(o.get("tf"), 0) >= rank
                    and float(o.get("score") or 0) >= self.cfg.opposite_min_score and o.get("id") not in st.get("opp", [])):
                return o
        return None

    # ---------- un trade ----------
    def _manage_one(self, t: dict, p, now: datetime, macro, opposite: dict) -> bool:
        cfg = self.cfg
        r0 = abs(float(t["entry_price"]) - float(t["sl_initial"] or 0))
        if r0 <= 0:
            return False
        tick = self.broker.tick(p.symbol)
        px = tick.bid if p.direction == "BUY" else tick.ask
        spread = max(0.0, tick.ask - tick.bid)
        sgn = 1.0 if p.direction == "BUY" else -1.0
        prog = (px - p.entry_price) * sgn / r0
        key = str(t["ticket"])
        st = self.state.setdefault(key, {"peak": 0.0, "ext": 0})
        prev_peak = float(st.get("peak", 0.0))
        st["peak"] = peak = max(prev_peak, prog)
        fam = self._family(t)
        spec = self.broker.symbol_spec(p.symbol)
        tf = t.get("timeframe") or "H1"
        cur_sl_r = (p.sl - p.entry_price) * sgn / r0 if p.sl else -1.0
        low_word = "creux" if sgn > 0 else "sommet"

        read = self._read(t, p, st)
        new_bar = read is not None and read.bar_time != st.get("bar")
        if read is not None:
            self.reads[t["ticket"]] = read
        buffer = (cfg.stop_buffer_atr * read.atr if read else 0.0) + spread
        gap_r = max(cfg.min_gap_atr * read.atr if read else 0.0, 2 * spread) / r0

        def r_of(price: float) -> float:
            return (price - p.entry_price) * sgn / r0

        # ---- mode : volatilité et fondamental règlent la « peur »
        be_trig, keep, be_text = cfg.be_trigger_r, cfg.keep_frac, "Plus de perte possible : stop au prix d'entrée"
        if read is not None and read.vol == "nerveux":
            be_trig, keep = cfg.be_trigger_nervous, cfg.keep_frac_nervous
        elif read is not None and read.vol == "calme":
            be_trig, keep = cfg.be_trigger_calm, cfg.keep_frac_calm
        tilt = 0.0
        if macro is not None:
            try:
                tilt = float(macro.tilt(p.symbol, p.direction)[0])
            except Exception:  # noqa: BLE001
                tilt = 0.0
        if tilt <= cfg.macro_against:
            be_trig, keep = min(be_trig, cfg.be_trigger_macro), max(keep, cfg.keep_frac_calm)
            be_text = "Le fondamental se retourne contre la position : stop au prix d'entrée plus tôt"

        age_bars = 0.0
        opened = _aware(t.get("open_time"))
        if opened:
            age_bars = (now - opened).total_seconds() / 60 / TF_MINUTES.get(tf, 60)
        stall = cfg.stall_bars.get(fam, 0)
        opp = self._opposite(t, p, opposite, st)

        # ---- 1) sortir ?
        why = st.get("exit") or self._should_close(t, fam, prog, peak, now)
        if not why and read is not None and new_bar and read.broke and read.last_pivot is not None \
                and (not p.sl or (read.last_pivot - p.sl) * sgn > 0):
            why = (f"le dernier {low_word} ({spec.round_price(read.last_pivot)}) est cassé par une bougie franche : "
                   "le scénario n'est plus valable")
        if not why and opp is not None and prog >= cfg.opposite_take_r:
            why = f"signal inverse du cerveau ({opp.get('strategy')} {opp.get('tf')}, score {float(opp.get('score') or 0):.0f}) : gain encaissé"
        if not why and stall and fam != "grand" and age_bars >= 2 * stall and prog < cfg.stall_close_below_r:
            why = f"le trade n'avance pas depuis {age_bars:.0f} bougies : l'agent libère le capital"
        if why:
            st["exit"] = why  # si le courtier refuse, on réessaie au cycle suivant
            self._close(t, p, prog, why)
            return True

        # ---- 2) protections ponctuelles décidées par le marché (mémorisées : le stop ne redescend jamais)
        floors: list = st.setdefault("floors", [])
        dirty = new_bar or peak != prev_peak or opp is not None
        if read is not None and new_bar:
            st["bar"] = read.bar_time
            under = read.bar_extreme - sgn * buffer
            if read.weak_break:
                floors.append([r_of(under), f"Mèche au-delà du dernier {low_word} : stop resserré derrière la bougie", True])
            elif read.big_bar_against:
                floors.append([r_of(under), f"Grosse bougie contraire ({abs(read.bar_body_atr):.1f} x la volatilité) : "
                                            "stop resserré derrière la bougie", True])
        if opp is not None:
            st.setdefault("opp", []).append(opp.get("id"))
            floors.append([(cur_sl_r + prog) / 2, f"Signal inverse du cerveau ({opp.get('strategy')} {opp.get('tf')}) : "
                                                  "risque restant divisé par deux", True])
        if stall and age_bars >= stall and peak < 0.5 and not st.get("stall"):
            st["stall"] = 1
            dirty = True
            floors.append([min(cfg.stall_tighten_r, (cur_sl_r + prog) / 2),
                           f"Le trade n'avance pas ({age_bars:.0f} bougies) : risque réduit de moitié", True])

        # ---- 3) nouveau stop : la meilleure des protections, jamais plus bas, jamais collé au prix
        news = self.calendar.block_reason(p.symbol, now)
        cands: list[tuple[float, str, bool]] = []
        if prog >= be_trig:
            cands.append((cfg.be_lock_r, be_text, tilt <= cfg.macro_against))
        if peak >= cfg.keep_from_peak_r:
            mood = f", marché {read.vol}" if read is not None and read.vol != "normal" else ""
            cands.append((keep * peak, f"Protection du gain : au moins {keep:.0%} du sommet ({peak:.1f} R{mood})", False))
        trail = float(t.get("trail") or 0)
        if trail > 0 and prog > 0:
            cands.append((r_of(px - sgn * trail), "Stop suiveur", False))
        if news and prog >= cfg.news_lock_r:
            cands.append((max(cfg.be_lock_r, prog - 0.3), f"Annonce imminente ({news}) : gain protégé", True))
        if read is not None and read.structure_level is not None \
                and r_of(read.structure_level - sgn * buffer) <= prog - gap_r:
            cands.append((r_of(read.structure_level - sgn * buffer),
                          f"Escalier : stop derrière le dernier {low_word} confirmé ({spec.round_price(read.structure_level)})",
                          False))
        cands += [(float(f[0]), str(f[1]), bool(f[2])) for f in floors]
        changed = False
        if cands:
            best_r, what, loud = max(cands, key=lambda x: x[0])
            target_r = min(best_r, prog - gap_r)
            if target_r > cur_sl_r + cfg.min_move_r:
                new_sl = spec.round_price(p.entry_price + sgn * target_r * r0)
                if new_sl != st.get("sl_refused"):
                    res = self.broker.modify(t["ticket"], new_sl, None)
                    if res.ok:
                        st.pop("sl_refused", None)
                        self.store.update_trade(t["ticket"], sl=res.sl, be_done=1 if target_r >= 0 else 0)
                        self.store.add_trade_event(t["ticket"], f"{what} -> SL {res.sl}")
                        self.event("gestion", f"{p.symbol} #{t['ticket']} {what} -> SL {res.sl} "
                                              f"(gain actuel {prog:+.1f} R, au mieux {peak:.1f} R)", notify=loud)
                        new_r = r_of(float(res.sl or new_sl))
                        if cur_sl_r < 0 <= new_r:   # le stop vient de passer le prix d'entrée : on prévient
                            from ..notify.formatter import _p, dist
                            self.event("gestion", f"🔒 {p.symbol} {p.direction} #{t['ticket']} protégée : stop à "
                                                  f"{_p(p.symbol, res.sl or new_sl)}, {'au-dessus' if sgn > 0 else 'au-dessous'} "
                                                  f"du prix d'entrée {_p(p.symbol, p.entry_price)} "
                                                  f"(+{dist(p.symbol, new_r * r0)} gardés). "
                                                  "Elle ne peut plus perdre.", notify=True)
                        changed = True
                    else:
                        st["sl_refused"] = new_sl
                        self.event("gestion", f"{p.symbol} #{t['ticket']} stop refusé : {res.message}", "warning")

        # ---- 4) objectif : repoussé si ça accélère, rapproché si ça faiblit, placé devant un obstacle
        if p.tp:
            tp_r = r_of(p.tp)
            max_ext = cfg.max_extensions if fam == "grand" else cfg.max_ext_moyen if fam == "moyen" else 0
            strong = read.momentum >= cfg.extend_momentum_atr if read is not None else True
            new_tp_r, tp_why = None, ""
            if int(st.get("ext", 0)) < max_ext and prog >= tp_r - cfg.extend_zone_r and prog > prev_peak and strong:
                new_tp_r, tp_why = tp_r + cfg.extend_step_r, "Mouvement fort : objectif repoussé"
            elif read is not None and new_bar and fam != "grand":
                if read.momentum <= -cfg.fade_momentum_atr and prog >= max(0.3, 0.5 * tp_r):
                    cand = prog + cfg.pull_keep_r
                    if cand < tp_r - 0.1:
                        new_tp_r, tp_why = cand, "Le mouvement faiblit : objectif rapproché"
                else:
                    ob = self._obstacles(t, p, px)
                    used = st.setdefault("obstacles", [])
                    for lvl in (ob[0] if ob else []):
                        cand = r_of(lvl - sgn * 0.1 * ob[1])
                        if cand >= max(cfg.obstacle_min_r, prog + 0.3) and cand < tp_r - 0.1 \
                                and round(lvl, 6) not in used:
                            used.append(round(lvl, 6))
                            new_tp_r = cand
                            tp_why = f"Obstacle solide à {spec.round_price(lvl)} avant l'objectif : objectif placé juste devant"
                            break
            if new_tp_r is not None and new_tp_r - prog >= gap_r:
                new_tp = spec.round_price(p.entry_price + sgn * new_tp_r * r0)
                res = self.broker.modify(t["ticket"], None, new_tp)
                if res.ok:
                    if new_tp_r > tp_r:
                        st["ext"] = int(st.get("ext", 0)) + 1
                    self.store.update_trade(t["ticket"], tp=res.tp)
                    self.store.add_trade_event(t["ticket"], f"{tp_why} -> TP {res.tp}")
                    self.event("gestion", f"{p.symbol} #{t['ticket']} {tp_why} -> TP {res.tp} (objectif {new_tp_r:.1f} R)",
                               notify=True)
                    changed = True
                else:
                    self.event("gestion", f"{p.symbol} #{t['ticket']} objectif refusé : {res.message}", "warning")
        return changed or dirty

    def _should_close(self, t: dict, fam: str, prog: float, peak: float, now: datetime) -> str:
        cfg = self.cfg
        if peak >= cfg.fade_min_peak_r and prog <= peak - cfg.fade_drop_r:
            return f"le gain s'essoufflait ({peak:.1f} R au mieux, retombé à {prog:.1f} R) : l'agent encaisse"
        if fam == "petit" and not in_window(t["symbol"], now):
            return "fin de la fenêtre de session : un petit gain ne traîne pas"
        friday = now.weekday() == 4 and (now.hour, now.minute) >= (cfg.friday_close_hour_utc, cfg.friday_close_minute)
        if friday and fam in ("petit", "moyen"):
            return "week-end : les petits et moyens trades ne restent pas ouverts"
        news = self.calendar.block_reason(t["symbol"], now)
        if news and fam == "petit" and prog >= cfg.news_lock_r:
            return f"annonce imminente ({news}) : petit gain encaissé avant la tempête"
        return ""

    def _close(self, t: dict, p, prog: float, why: str) -> bool:
        last = self._fail_at.get(t["ticket"])
        if last and time.time() - last < 60:
            return False  # refus récent du courtier (marché fermé...) : on réessaie dans une minute
        res = self.broker.close(t["ticket"])
        if not res.ok:
            self._fail_at[t["ticket"]] = time.time()
            self.event("gestion", f"{p.symbol} #{t['ticket']} clôture refusée : {res.message}", "warning")
            return False
        self._fail_at.pop(t["ticket"], None)
        an = t.get("analysis") or {}
        self.store.update_trade(t["ticket"], analysis={**(an if isinstance(an, dict) else {}),
                                                       "closed_by": "gardien", "close_note": why})
        self.store.add_trade_event(t["ticket"], f"Clôturé par le gardien : {why}")
        self.event("gestion", f"{p.symbol} #{t['ticket']} clôturé à {prog:+.1f} R — {why}", notify=True)
        self.state.pop(str(t["ticket"]), None)
        return True

    def snapshot(self) -> dict:
        """Ce que le gardien voit pour chaque position (tableau de bord)."""
        return {str(k): {"tf": r.tf, "vol": r.vol, "vol_ratio": round(r.vol_ratio, 2), "momentum": round(r.momentum, 2),
                         "last_pivot": r.last_pivot, "structure_level": r.structure_level, "bar_time": r.bar_time}
                for k, r in self.reads.items()}

