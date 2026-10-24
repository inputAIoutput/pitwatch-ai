import math
from typing import Dict, List, Optional, Tuple
from pydantic import BaseModel


class CircuitBounds(BaseModel):
    min_x: float
    max_x: float
    min_y: float
    max_y: float


# Calibrated coordinate bounds for popular Formula 1 circuits
CIRCUIT_PRESETS: Dict[str, CircuitBounds] = {
    "silverstone": CircuitBounds(min_x=-3500.0, max_x=3500.0, min_y=-2500.0, max_y=2500.0),
    "monza": CircuitBounds(min_x=-4500.0, max_x=4500.0, min_y=-2000.0, max_y=2000.0),
    "monaco": CircuitBounds(min_x=-1500.0, max_x=1500.0, min_y=-1500.0, max_y=1500.0),
    "spa": CircuitBounds(min_x=-5000.0, max_x=5000.0, min_y=-4000.0, max_y=4000.0),
    "yas marina": CircuitBounds(min_x=-4000.0, max_x=4000.0, min_y=-3000.0, max_y=3000.0),
    "abu dhabi": CircuitBounds(min_x=-4000.0, max_x=4000.0, min_y=-3000.0, max_y=3000.0),
    "kuala lumpur": CircuitBounds(min_x=-5500.0, max_x=6800.0, min_y=-6000.0, max_y=4200.0),
    "sepang": CircuitBounds(min_x=-5500.0, max_x=6800.0, min_y=-6000.0, max_y=4200.0),
    "singapore": CircuitBounds(min_x=-13500.0, max_x=1500.0, min_y=-5200.0, max_y=4400.0),
    "marina bay": CircuitBounds(min_x=-13500.0, max_x=1500.0, min_y=-5200.0, max_y=4400.0),
    "austin": CircuitBounds(min_x=-3300.0, max_x=16500.0, min_y=-4500.0, max_y=7000.0),
    "cota": CircuitBounds(min_x=-3300.0, max_x=16500.0, min_y=-4500.0, max_y=7000.0),
    "circuit of the americas": CircuitBounds(min_x=-3300.0, max_x=16500.0, min_y=-4500.0, max_y=7000.0),
    "united states": CircuitBounds(min_x=-3300.0, max_x=16500.0, min_y=-4500.0, max_y=7000.0),
}


class TrackCenterline:
    """Precomputed 2D circuit centerline loop with segment lengths and cumulative arc distances."""

    def __init__(
        self,
        waypoints: List[Tuple[float, float]],
        sector_splits: Optional[Tuple[float, float]] = (0.33, 0.66),
    ):
        if len(waypoints) < 3:
            raise ValueError("Track centerline requires at least 3 waypoints to form a loop.")

        self.waypoints: List[Tuple[float, float]] = waypoints
        self.sector_splits: Tuple[float, float] = sector_splits or (0.33, 0.66)

        # Precompute segment geometry
        n = len(waypoints)
        self.segments_dx: List[float] = []
        self.segments_dy: List[float] = []
        self.segments_len_sq: List[float] = []
        self.segments_len: List[float] = []
        self.cumulative_dist: List[float] = [0.0]

        total = 0.0
        for i in range(n):
            p1 = waypoints[i]
            p2 = waypoints[(i + 1) % n]
            dx = p2[0] - p1[0]
            dy = p2[1] - p1[1]
            length_sq = dx * dx + dy * dy
            length = math.sqrt(length_sq)

            self.segments_dx.append(dx)
            self.segments_dy.append(dy)
            self.segments_len_sq.append(length_sq if length_sq > 0.0 else 1e-6)
            self.segments_len.append(length)

            total += length
            if i < n - 1:
                self.cumulative_dist.append(total)

        self.total_length: float = total if total > 0.0 else 1.0

    def project_point(self, x: float, y: float, sector: Optional[int] = None) -> float:
        """Projects (x, y) onto the closest track segment and returns lap progress in [0.0, 1.0]."""
        n = len(self.waypoints)

        # Determine segment search range based on sector anchoring if provided
        start_idx = 0
        end_idx = n
        if sector == 1:
            end_idx = int(n * (self.sector_splits[0] + 0.10)) + 1
        elif sector == 2:
            start_idx = max(0, int(n * (self.sector_splits[0] - 0.10)))
            end_idx = min(n, int(n * (self.sector_splits[1] + 0.10)) + 1)
        elif sector == 3:
            start_idx = max(0, int(n * (self.sector_splits[1] - 0.10)))

        best_dist_sq = float("inf")
        best_arc_dist = 0.0

        for i in range(start_idx, end_idx):
            ax, ay = self.waypoints[i]
            dx = self.segments_dx[i]
            dy = self.segments_dy[i]
            len_sq = self.segments_len_sq[i]

            # Parametric projection t
            ux = x - ax
            uy = y - ay
            t = (ux * dx + uy * dy) / len_sq
            t_clamped = max(0.0, min(1.0, t))

            # Nearest point on segment
            proj_x = ax + t_clamped * dx
            proj_y = ay + t_clamped * dy

            dist_sq = (x - proj_x) ** 2 + (y - proj_y) ** 2
            # Prefer earlier segments on tie (especially segment 0 over segment N-1 at start/finish)
            if dist_sq < best_dist_sq - 1e-5:
                best_dist_sq = dist_sq
                seg_arc = self.cumulative_dist[i] + t_clamped * self.segments_len[i]
                best_arc_dist = seg_arc

        progress = best_arc_dist / self.total_length
        if progress >= 0.999:
            w0 = self.waypoints[0]
            d0_sq = (x - w0[0]) ** 2 + (y - w0[1]) ** 2
            if d0_sq < 100.0:
                progress = 0.0
        return max(0.0, min(1.0, progress))


# Calibrated 2D Track Centerline Waypoints (ordered loop from Start/Finish through S1 -> S2 -> S3 -> S/F)
CIRCUIT_WAYPOINTS: Dict[str, List[Tuple[float, float]]] = {
    # Sepang International Circuit (Kuala Lumpur): 5.543 km, 15 turns
    # Main Straight -> T1/T2 Hairpin -> T3 -> T4 -> T5/T6 Sweeper -> T7/T8 -> T9 -> T10 -> T11 -> T12/T13 -> T14 -> Back Straight -> T15
    "sepang": [
        (0.0, -5200.0),       # Start / Finish line (progress ~ 0.0)
        (-1500.0, -5000.0),   # Main straight acceleration
        (-3500.0, -4900.0),   # Approaching Turn 1 braking zone
        (-4800.0, -4800.0),   # Turn 1 apex (tight downhill right hairpin)
        (-4500.0, -4200.0),   # Turn 2 apex (tight uphill left)
        (-3800.0, -3200.0),   # Turn 3 acceleration curve
        (-2500.0, -2000.0),   # Run down to Turn 4
        (-1400.0, -1100.0),   # Turn 4 apex (90-degree left hander)
        (-1800.0, -100.0),    # Acceleration out of Turn 4 (Sector 1 transition)
        (-2500.0, 1000.0),    # Turn 5 entry (fast sweeping left)
        (-2200.0, 2000.0),    # Turn 6 apex (high G right flick)
        (-1200.0, 2800.0),    # Short chute between Turns 6 and 7
        (-200.0, 3500.0),     # Turn 7 apex (medium speed right)
        (1000.0, 3400.0),     # Turn 8 apex (medium speed right)
        (2200.0, 2800.0),     # Descent towards Turn 9
        (3200.0, 1800.0),     # Turn 9 apex (steep uphill slow left hairpin)
        (3800.0, 1200.0),     # Acceleration out of Turn 9 (Sector 2 transition)
        (4400.0, 500.0),      # Turn 10 apex (fast downhill right)
        (5200.0, -600.0),     # Run down to Turn 11
        (5800.0, -1500.0),    # Turn 11 apex (fast off-camber right)
        (6200.0, -2500.0),    # Turn 12 fast sweeping left
        (5800.0, -3400.0),    # Turn 13 apex
        (5200.0, -4200.0),    # Turn 14 entry (tight right onto back straight)
        (4600.0, -4700.0),    # Turn 14 exit (Sector 3 transition)
        (3200.0, -5000.0),    # Back Straight (parallel to pit straight)
        (1500.0, -5300.0),    # Back Straight DRS zone
        (-800.0, -5600.0),    # Back Straight braking zone for final turn
        (-3800.0, -5800.0),   # Turn 15 entry (heavy braking hairpin)
        (-4600.0, -5600.0),   # Turn 15 apex (tight left hairpin onto main straight)
        (-2500.0, -5350.0),   # Exit of Turn 15 accelerating towards S/F line
    ],
    # Silverstone: 5.891 km, 18 turns
    # Hamilton Straight -> Abbey/Farm -> Village/Loop -> Wellington Straight -> Brooklands/Luffield -> Copse -> Maggotts/Becketts/Chapel -> Hangar Straight -> Stowe -> Vale/Club
    "silverstone": [
        (-1200.0, -1800.0),   # Hamilton Straight (Start / Finish)
        (-400.0, -2200.0),    # Abbey (Turn 1)
        (500.0, -2100.0),     # Farm Curve (Turn 2)
        (1300.0, -1600.0),    # Village (Turn 3)
        (1100.0, -900.0),     # The Loop (Turn 4 hairpin)
        (1500.0, -300.0),     # Aintree (Turn 5)
        (1800.0, 400.0),      # Wellington Straight (Sector 1 exit)
        (2100.0, 1500.0),     # Approaching Brooklands
        (1800.0, 2200.0),     # Brooklands (Turn 6)
        (1000.0, 2300.0),     # Luffield (Turn 7 long right)
        (200.0, 2100.0),      # Woodcote (Turn 8)
        (-600.0, 1900.0),     # National Pit Straight
        (-1600.0, 1600.0),    # Copse (Turn 9 high-speed right)
        (-2400.0, 1200.0),    # Maggotts (Turn 10)
        (-3000.0, 600.0),     # Becketts (Turns 11-12)
        (-2800.0, -100.0),    # Chapel (Turn 13 exit onto Hangar Straight, S2 exit)
        (-2600.0, -800.0),    # Hangar Straight
        (-2300.0, -1600.0),   # Hangar Straight DRS
        (-2100.0, -2200.0),   # Stowe (Turn 15)
        (-1800.0, -2400.0),   # Vale (Turn 16 chicane)
        (-1500.0, -2000.0),   # Club (Turn 17-18 onto Hamilton Straight)
    ],
    # Autodromo Nazionale Monza: 5.793 km, 11 turns
    # Rettifilo Tribune -> Prima Variante -> Curva Grande -> Variante della Roggia -> Lesmo 1 & 2 -> Serraglio -> Ascari -> Rettifilo Posteriore -> Parabolica
    "monza": [
        (-3000.0, -1200.0),   # Start / Finish line
        (-1200.0, -1200.0),   # Main Straight full throttle
        (500.0, -1200.0),     # Heavy braking zone for Variante del Rettifilo
        (1000.0, -1050.0),    # Turn 1-2 chicane
        (1800.0, -600.0),     # Exit into Curva Grande (Turn 3)
        (2600.0, 200.0),      # Sweeping Curva Grande
        (3200.0, 1100.0),     # Run to Variante della Roggia (Sector 1 exit)
        (3100.0, 1600.0),     # Variante della Roggia (Turns 4-5 chicane)
        (2500.0, 1800.0),     # Curva di Lesmo 1 (Turn 6)
        (1800.0, 1800.0),     # Chute to Lesmo 2
        (1200.0, 1700.0),     # Curva di Lesmo 2 (Turn 7)
        (200.0, 1500.0),      # Curva del Serraglio under railway bridge
        (-1000.0, 1200.0),    # Run to Variante Ascari
        (-2200.0, 800.0),     # Variante Ascari entry (Turn 8)
        (-2800.0, 600.0),     # Variante Ascari apex (Turn 9-10)
        (-3500.0, 100.0),     # Rettifilo Posteriore (Back Straight, Sector 2 exit)
        (-4100.0, -600.0),    # Approaching Parabolica
        (-4200.0, -1300.0),   # Curva Parabolica / Alboreto (Turn 11 entry)
        (-3800.0, -1500.0),   # Curva Parabolica apex
        (-3400.0, -1300.0),   # Parabolica exit onto main straight
    ],
    # Circuit de Spa-Francorchamps: 7.004 km, 19 turns
    # Start/Finish -> La Source -> Eau Rouge/Raidillon -> Kemmel -> Les Combes/Malmedy -> Bruxelles -> Pouhon -> Campus/Stavelot -> Blanchimont -> Bus Stop
    "spa": [
        (-2200.0, 800.0),     # Start / Finish line
        (-1800.0, 400.0),     # La Source (Turn 1 tight hairpin)
        (-1500.0, 600.0),     # Downhill descent to Eau Rouge
        (-1000.0, 1200.0),    # Eau Rouge compression (Turn 2)
        (-500.0, 1700.0),     # Raidillon uphill crest (Turn 3-4)
        (500.0, 2500.0),      # Kemmel Straight entry
        (1800.0, 3300.0),     # Kemmel Straight top speed
        (2700.0, 3600.0),     # Les Combes braking (Sector 1 exit)
        (3300.0, 3400.0),     # Les Combes chicane (Turns 5-6)
        (3600.0, 3000.0),     # Malmedy (Turn 7)
        (3800.0, 2200.0),     # Bruxelles (Turn 8 downhill right hairpin)
        (3400.0, 1500.0),     # Speaker's Corner / Turn 9
        (2600.0, 500.0),      # Double Gauche / Pouhon entry (Turn 10)
        (1700.0, -500.0),     # Pouhon exit (Turn 11)
        (1100.0, -1500.0),    # Fagnes / Pif-Paf chicane (Turns 12-13)
        (300.0, -2400.0),     # Campus (Turn 14)
        (-300.0, -3200.0),    # Stavelot (Turn 15, Sector 2 exit)
        (-1200.0, -3500.0),   # Courbe Paul Frère
        (-2200.0, -3100.0),   # Blanchimont high-speed flat-out left (Turns 16-17)
        (-3200.0, -1800.0),   # Run to Bus Stop chicane
        (-3200.0, -500.0),    # Bus Stop chicane (Turns 18-19)
        (-2600.0, 400.0),     # Bus Stop exit onto main straight
    ],
    # Circuit de Monaco: 3.337 km, 19 turns
    # Boulevard Albert 1er -> Sainte Dévote -> Beau Rivage -> Massenet -> Casino -> Mirabeau -> Hairpin -> Portier -> Tunnel -> Chicane -> Tabac -> Piscine -> Rascasse -> Noghès
    "monaco": [
        (-400.0, -1000.0),    # Boulevard Albert 1er (Start / Finish)
        (200.0, -900.0),      # Sainte Dévote (Turn 1 tight right)
        (500.0, -400.0),      # Beau Rivage uphill climb
        (750.0, 200.0),       # Massenet (Turn 2 long left)
        (650.0, 650.0),       # Casino Square (Turn 3, Sector 1 exit)
        (400.0, 850.0),       # Mirabeau Haute (Turn 4)
        (50.0, 1050.0),       # Grand Hotel Fairpin (Turn 5 slow hairpin)
        (-250.0, 950.0),      # Mirabeau Bas (Turn 6)
        (-550.0, 800.0),      # Portier (Turn 7 onto Tunnel entry)
        (-850.0, 500.0),      # Tunnel entry
        (-1150.0, -100.0),    # Tunnel exit / highest speed
        (-1100.0, -500.0),    # Nouvelle Chicane (Turns 8-9)
        (-800.0, -750.0),     # Tabac (Turn 10 left, Sector 2 exit)
        (-550.0, -850.0),     # Louis Chiron (Turn 11-12)
        (-300.0, -900.0),     # Piscine swimming pool chicane (Turns 13-14)
        (-100.0, -1050.0),    # La Rascasse (Turn 15 right hairpin)
        (-250.0, -1120.0),    # Antony Noghès (Turn 16 onto pit straight)
    ],
    # Marina Bay Street Circuit (Singapore Grand Prix): 4.940 km, 19 turns
    "singapore": [
        (1016.0, -230.0),     # Start/Finish main straight
        (794.0, 1269.0),      # Approaching T1
        (601.0, 2865.0),      # Pit straight exit
        (330.0, 3549.0),      # Braking for T1 Sheares
        (-263.0, 3748.0),     # T1 Sheares entry
        (-928.0, 4053.0),     # T2 Sheares apex
        (-1146.0, 3562.0),    # T3 Sheares exit
        (-880.0, 2400.0),     # T4 Republic Blvd
        (-467.0, 1098.0),     # Descent towards T5
        (-766.0, 273.0),      # T5 Raffles Blvd right
        (-2003.0, 191.0),     # Raffles Blvd straight (DRS 2)
        (-3433.0, 308.0),     # T6 kink
        (-5205.0, 508.0),     # Raffles Blvd speed trap
        (-6795.0, 1350.0),    # Braking for Memorial Corner
        (-7932.0, 2067.0),    # T7 Memorial Corner entry
        (-8533.0, 2037.0),    # T7 Memorial Corner apex
        (-9083.0, 1203.0),    # Run to Stamford
        (-9442.0, 555.0),     # T8 Stamford entry
        (-9764.0, 649.0),     # T8 Stamford apex
        (-10248.0, 1234.0),   # Run to Padang
        (-10763.0, 1624.0),   # T9 Padang entry
        (-11251.0, 1544.0),   # T9 Padang apex
        (-11971.0, 334.0),    # Run down St Andrew's Rd
        (-12772.0, -1061.0),  # T10 Singapore Sling
        (-13216.0, -2028.0),  # T11 Anderson Bridge entry
        (-12801.0, -2611.0),  # T12 Anderson Bridge exit
        (-12253.0, -2994.0),  # Approaching Fullerton
        (-11992.0, -3767.0),  # T13 Fullerton hairpin entry
        (-11243.0, -4439.0),  # T13 Fullerton hairpin apex
        (-10893.0, -4883.0),  # T13 Fullerton hairpin exit
        (-10629.0, -4726.0),  # Esplanade Drive (DRS 3)
        (-10518.0, -4135.0),  # Run to Connaught
        (-10292.0, -2819.0),  # Esplanade Drive mid
        (-9969.0, -1248.0),   # Braking for Connaught
        (-9538.0, -56.0),     # T14 Connaught entry
        (-9169.0, 103.0),     # T14 Connaught apex
        (-8497.0, -428.0),    # T15 Raffles Ave entry
        (-7567.0, -1188.0),   # T16 Bay Straight (DRS 4)
        (-6331.0, -1467.0),   # Raffles Ave straight
        (-4657.0, -1574.0),   # Bay section straight
        (-3101.0, -1628.0),   # Bay section exit
        (-2512.0, -1814.0),   # T16 entry
        (-2202.0, -2424.0),   # T17 Waterfront chicane
        (-1517.0, -2608.0),   # T18 left kink
        (-367.0, -2643.0),    # T19 entry
        (848.0, -2371.0),     # T19 exit onto main straight
        (1168.0, -1311.0),    # Pit straight
    ],
    # Circuit of the Americas (COTA / United States Grand Prix): 5.513 km, 20 turns
    # Main Straight -> Big Red (T1) -> The Esses (T2-T6) -> T7-T9 -> West Hairpin (T11) -> 1.1km Back Straight (DRS 2) -> T12 -> Stadium (T13-T15) -> Carousel (T16-T18) -> T19-T20 -> Pit Straight (DRS 1)
    "austin": [
        (-1113.0, -560.0),    # Start / Finish line
        (-216.0, -1246.0),    # Main straight uphill climb (DRS 1)
        (626.0, -1892.0),     # Approaching crest
        (1693.0, -2708.0),    # Heavy braking for T1
        (2373.0, -3235.0),    # T1 Big Red hairpin entry
        (3210.0, -3904.0),    # T1 Big Red hairpin apex
        (3786.0, -3584.0),    # T1 downhill exit into esses
        (3369.0, -2460.0),    # Turn 2 right sweeper
        (3540.0, -1441.0),    # The Esses entry (Turn 3)
        (4281.0, -809.0),     # Turn 4 left
        (5319.0, -136.0),     # Turn 5 right
        (5906.0, 751.0),      # Turn 6 left (Sector 1 exit)
        (6632.0, 1320.0),     # Turn 7 fast right
        (7145.0, 2433.0),     # Turn 8 sweeping right
        (7986.0, 2750.0),     # Turn 9 blind crest
        (9053.0, 2344.0),     # Turn 10 downhill left
        (9988.0, 2937.0),     # Approach to hairpin
        (10790.0, 3205.0),    # Hard braking for Turn 11
        (11771.0, 2840.0),    # Turn 11 entry
        (12796.0, 3110.0),    # Turn 11 West Hairpin apex
        (13742.0, 3816.0),    # Turn 11 exit onto Back Straight
        (14466.0, 4712.0),    # Back Straight DRS 2 activation
        (15049.0, 5428.0),    # Back Straight top speed
        (15563.0, 6310.0),    # Back Straight speed trap
        (14527.0, 6235.0),    # Back Straight braking marker
        (13479.0, 5863.0),    # Approaching Turn 12
        (12349.0, 5519.0),    # Turn 12 braking zone (Sector 2 exit)
        (11288.0, 5240.0),    # Turn 12 90-degree left entry
        (10404.0, 5031.0),    # Turn 12 apex
        (9125.0, 4766.0),     # Turn 13 right into stadium
        (8122.0, 4587.0),     # Turn 14 plaza
        (7195.0, 4455.0),     # Turn 15 tight left
        (5844.0, 4318.0),     # Stadium exit
        (4878.0, 4221.0),     # Chute to multi-apex carousel
        (4008.0, 3967.0),     # Turn 16 Carousel entry
        (4597.0, 3036.0),     # Turn 16-17 Carousel mid-apex
        (4998.0, 2154.0),     # Turn 17-18 Carousel sustaining right
        (4117.0, 2186.0),     # Turn 18 exit
        (3495.0, 3057.0),     # Short straight to Turn 19
        (2897.0, 2709.0),     # Turn 19 entry
        (3534.0, 1848.0),     # Turn 19 apex fast left
        (3528.0, 436.0),      # Run to Turn 20 final corner
        (2937.0, 13.0),       # Turn 20 braking
        (1853.0, 41.0),       # Turn 20 final apex onto pit straight
        (1030.0, 763.0),      # Pit straight acceleration
        (418.0, 1664.0),      # Pit straight mid
        (-507.0, 1845.0),     # Pit straight DRS 1 line
        (-1559.0, 1369.0),    # Pit straight
        (-2465.0, 903.0),     # Main straight timing line approach
        (-2046.0, 85.0),      # Pit lane entry divider
        (-1175.0, -513.0),    # Start / Finish line return
    ],
}
# Alias mapping for circuit name lookups
CIRCUIT_WAYPOINTS["kuala lumpur"] = CIRCUIT_WAYPOINTS["sepang"]
CIRCUIT_WAYPOINTS["marina bay"] = CIRCUIT_WAYPOINTS["singapore"]
CIRCUIT_WAYPOINTS["marina bay street circuit"] = CIRCUIT_WAYPOINTS["singapore"]
CIRCUIT_WAYPOINTS["cota"] = CIRCUIT_WAYPOINTS["austin"]
CIRCUIT_WAYPOINTS["circuit of the americas"] = CIRCUIT_WAYPOINTS["austin"]
CIRCUIT_WAYPOINTS["united states"] = CIRCUIT_WAYPOINTS["austin"]



class CoordinateNormalizer:
    """Normalizes raw F1 Cartesian track coordinates into [-1.0, 1.0] and progress into [0.0, 1.0]."""

    def __init__(
        self,
        bounds: Optional[CircuitBounds] = None,
        centerline: Optional[TrackCenterline] = None,
    ):
        self.bounds = bounds or CircuitBounds(
            min_x=-5000.0,
            max_x=5000.0,
            min_y=-5000.0,
            max_y=5000.0,
        )
        self.centerline = centerline

    @classmethod
    def for_circuit(cls, circuit_name: str) -> "CoordinateNormalizer":
        key = circuit_name.lower().strip()
        bounds = CIRCUIT_PRESETS.get(
            key, CircuitBounds(min_x=-5000.0, max_x=5000.0, min_y=-5000.0, max_y=5000.0)
        )
        waypoints = CIRCUIT_WAYPOINTS.get(key)
        centerline = TrackCenterline(waypoints=waypoints) if waypoints else None
        return cls(bounds=bounds, centerline=centerline)

    def normalize_point(self, x: float, y: float) -> Tuple[float, float]:
        dx = self.bounds.max_x - self.bounds.min_x
        dy = self.bounds.max_y - self.bounds.min_y

        if dx <= 0.0:
            norm_x = 0.0
        else:
            norm_x = 2.0 * ((x - self.bounds.min_x) / dx) - 1.0

        if dy <= 0.0:
            norm_y = 0.0
        else:
            norm_y = 2.0 * ((y - self.bounds.min_y) / dy) - 1.0

        # Strict clamping within [-1.0, 1.0]
        clamped_x = max(-1.0, min(1.0, norm_x))
        clamped_y = max(-1.0, min(1.0, norm_y))
        return clamped_x, clamped_y

    def normalize_progress(self, progress: Optional[float]) -> float:
        if progress is None:
            return 0.0
        return max(0.0, min(1.0, float(progress)))

    def calculate_lap_progress(self, x: float, y: float, sector: Optional[int] = None) -> float:
        """Projects raw coordinates onto the circuit spline and returns normalized progress in [0.0, 1.0]."""
        if self.centerline is not None:
            return self.centerline.project_point(x, y, sector=sector)
        # Fallback: estimate from normalized bounding box diagonal if no centerline is defined
        nx, ny = self.normalize_point(x, y)
        angle = math.atan2(ny, nx)  # [-pi, pi]
        prog = (angle + math.pi) / (2.0 * math.pi)
        return max(0.0, min(1.0, prog))
