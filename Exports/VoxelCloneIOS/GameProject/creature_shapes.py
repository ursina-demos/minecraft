"""Original model sheets: each tuple names a solid, its center, dimensions and ink."""

DARK = 0x253345
CREAM = 0xF5EACF
GOLD = 0xF6BB54
AQUA = 0x74E7CE


def walker(height, width, coat, trim, mask, crest=False):
    """Lantern-faced travelers with a neck wrap, gloves and two booted feet."""
    def piece(name, center, size, ink):
        return name, tuple(v * a for v,a in zip(center,(width,height,width))), tuple(v*a for v,a in zip(size,(width,height,width))), ink
    boxes = [
        piece("body", (0,.55,0), (.57,.30,.38), coat),
        piece("robe", (0,.405,.005), (.64,.15,.43), trim),
        piece("collar", (0,.734,0), (.62,.065,.44), trim),
        piece("head", (0,.865,.015), (.54,.218,.44), mask),
        piece("brow", (0,.972,.012), (.63,.055,.50), coat),
        piece("visor", (0,.874,.241), (.45,.080,.022), DARK),
        piece("mark", (.19,.59,.197), (.082,.083,.012), GOLD),
    ]
    for side, sign in (("l",-1),("r",1)):
        boxes.extend((
            piece("eye_"+side, (.132*sign,.88,.257), (.077,.037,.025), AQUA),
            piece("arm_"+side, (.385*sign,.532,.005), (.158,.375,.235), coat),
            piece("hand_"+side, (.385*sign,.325,.025), (.173,.076,.24), mask),
            piece("leg_"+side, (.166*sign,.204,-.015), (.182,.336,.223), DARK),
            piece("boot_"+side, (.166*sign,.044,.032), (.218,.088,.327), trim),
        ))
        if crest:
            boxes.append(piece("fin_"+side, (.285*sign,.986,.012), (.094,.119,.178), trim))
    return boxes


def _fit_creature(parts, width, height, back, front):
    """Fit the sculpt to its established collision envelope, with feet at zero."""
    lo = [min(center[i] - size[i] / 2 for _, center, size, _ in parts) for i in range(3)]
    hi = [max(center[i] + size[i] / 2 for _, center, size, _ in parts) for i in range(3)]
    origin = (-width / 2, 0, back)
    factors = tuple(s / (b - a) for s, a, b in zip((width, height, front - back), lo, hi))
    fitted = []
    for name, center, size, ink in parts:
        pos = tuple(origin[i] + (center[i] - lo[i]) * factors[i] for i in range(3))
        fitted.append((name, pos, tuple(s * f for s, f in zip(size, factors)), ink))
    return fitted


def sentinel():
    """A long-limbed night wanderer with an obsidian crest and lilac eye slits."""
    night, slate, joint = 0x171424, 0x2F293D, 0x493851
    eye = 0xD1A5F5
    parts = [
        ("body", (0, 1.86, 0), (.315, .76, .218), night),
        ("shoulders", (0, 2.21, 0), (.55, .108, .238), slate),
        ("hips", (0, 1.448, -.008), (.31, .128, .205), slate),
        ("neck", (0, 2.34, .001), (.136, .214, .146), joint),
        ("head", (0, 2.692, 0), (.49, .441, .337), night),
        ("brow", (0, 2.906, -.012), (.45, .113, .289), slate),
        ("visor", (0, 2.637, .174), (.447, .087, .016), 0x211B32),
        ("mark", (.094, 2.07, .117), (.067, .163, .012), 0x534057),
    ]
    for side, sign in (("l", -1), ("r", 1)):
        parts.extend([
            ("eye_" + side, (sign * .145, 2.644, .186), (.127, .037, .016), eye),
            ("eye_tip_" + side, (sign * .077, 2.627, .187), (.024, .027, .015), eye),
            ("arm_" + side, (sign * .279, 1.516, 0), (.078, 1.484, .101), night),
            ("arm_band_" + side, (sign * .279, 1.441, .001), (.086, .048, .11), joint),
            ("hand_" + side, (sign * .279, .734, .012), (.101, .152, .124), slate),
            ("leg_" + side, (sign * .107, 1.059, -.004), (.103, .702, .124), night),
            ("shin_" + side, (sign * .107, .399, -.004), (.098, .626, .12), night),
            ("leg_band_" + side, (sign * .107, .716, -.004), (.109, .053, .131), joint),
            ("boot_" + side, (sign * .107, .075, .011), (.122, .15, .175), slate),
        ])
    return _fit_creature(parts, .6601, 2.96484075, -.1666, .18865)


def moss_striker():
    """A four-footed seedpod with two vents in its moss-covered face."""
    leaf, moss, root, shade = 0x648B49, 0x91AB5C, 0x475C36, 0x283C37
    parts = [
        ("body", (0, .878, 0), (.356, .733, .257), leaf),
        ("pod", (0, .598, -.001), (.461, .159, .305), root),
        ("vine", (-.079, .956, .135), (.054, .56, .023), 0xA8B268),
        ("collar", (0, 1.258, 0), (.392, .079, .278), root),
        ("head", (0, 1.49, .004), (.535, .402, .396), leaf),
        ("brow", (-.041, 1.7, -.005), (.446, .108, .346), moss),
        ("peak", (-.159, 1.771, -.041), (.107, .069, .118), 0x9DB963),
        ("nose", (0, 1.389, .21), (.287, .088, .048), root),
    ]
    for side, sign in (("l", -1), ("r", 1)):
        parts.extend([
            ("eye_" + side, (sign * .165, 1.508, .208), (.099, .069, .022), shade),
            ("eye_rim_" + side, (sign * .173, 1.554, .21), (.132, .028, .023), moss),
            ("vent_" + side, (sign * .066, 1.387, .24), (.033, .058, .012), shade),
        ])
        for end, depth in (("f", .117), ("b", -.119)):
            # Flared roots meet below the narrow stem, in diagonally paired strides.
            part = end + side
            parts.extend([
                ("leg_" + part, (sign * .203, .392, depth), (.181, .466, .136), leaf),
                ("root_" + part, (sign * .255, .112, depth), (.27, .224, .157), root),
            ])
    return _fit_creature(parts, .81098, 1.75644, -.20468, .23177)


def bone_archer():
    """Weathered chalk bones, a hollow ribcage and a notched stone brow."""
    bone, pale, shadow, socket = 0xD3CDB7, 0xEAE3CD, 0xA69F90, 0x363840
    parts = [
        ("body", (0, 1.041, -.042), (.109, .61, .113), shadow),
        ("shoulders", (0, 1.315, -.006), (.482, .098, .171), bone),
        ("hips", (0, .717, 0), (.359, .134, .198), bone),
        ("neck", (0, 1.397, .006), (.128, .121, .132), shadow),
        ("head", (0, 1.628, -.004), (.442, .293, .301), bone),
        ("brow", (-.008, 1.78, -.012), (.412, .111, .279), pale),
        ("jaw", (0, 1.474, .031), (.277, .073, .223), shadow),
        ("nose", (.007, 1.568, .155), (.043, .063, .018), socket),
    ]
    for side, sign in (("l", -1), ("r", 1)):
        parts.extend([
            ("eye_" + side, (sign * .121, 1.65, .158), (.109, .081, .025), socket),
            ("eye_rim_" + side, (sign * .113, 1.703, .163), (.153, .031, .028), pale),
            ("arm_" + side, (sign * .295, .997, 0), (.089, .734, .103), bone),
            ("arm_band_" + side, (sign * .295, .99, -.001), (.123, .091, .124), shadow),
            ("hand_" + side, (sign * .3, .611, .021), (.133, .116, .142), pale),
            ("leg_" + side, (sign * .112, .379, -.009), (.098, .618, .114), bone),
            ("leg_band_" + side, (sign * .112, .37, .001), (.131, .088, .134), pale),
            ("boot_" + side, (sign * .112, .063, .03), (.14, .126, .187), shadow),
        ])
        for i, width in enumerate((.184, .158, .129)):
            parts.append((f"rib_{side}{i}", (sign * (width / 2 + .038), 1.225 - i * .122, .014),
                          (width, .046, .148), pale if i == 0 else bone))
    return _fit_creature(parts, .74497, 1.849075, -.18802, .212905)


def grazer(h, w, length, hide, patch, muzzle, kind):
    """Four-legged rounded silhouettes made from overlapping rectangular solids."""
    boxes=[("body",(0,.58*h,0),(w,.49*h,length),hide),
           ("back",(0,.84*h,-.11*length),(.73*w,.12*h,.64*length),patch),
           ("head",(0,.76*h,.53*length),(.68*w,.36*h,.43*length),hide),
           ("nose",(0,.67*h,.78*length),(.54*w,.16*h,.16*length),muzzle)]
    for s,k in (("l",-1),("r",1)):
        boxes += [("eye_"+s,(k*w*.243,.8*h,.75*length),(w*.10,h*.077,length*.022),DARK),
                  ("ear_"+s,(k*w*.325,.96*h,.43*length),(w*.17,h*.21,length*.11),patch)]
        if kind in ('cow','hoglin','zoglin'):
            boxes.append(("horn_"+s,(k*.35*w,.84*h,.63*length),(.13*w,.25*h,.12*length),CREAM))
        for end,z in (('f',.33),('b',-.34)):
            boxes.append(("leg_"+end+s,(k*w*.31,h*.203,length*z),(w*.174,h*.406,length*.158),patch))
    if kind in ('cat','wolf'):
        boxes.append(("tail",(0,.79*h,-.596*length),(.17*w,.46*h,.25*length),patch))
    return boxes


def fledgling():
    return [
        ("body",(0,.49,0),(.61,.55,.72),0x579B9D),
        ("head",(0,.90,.244),(.44,.38,.43),0x83C4B5),
        ("peak",(0,1.14,.20),(.13,.21,.15),0xE59450),
        ("bill",(0,.81,.507),(.32,.107,.18),GOLD),
        ("tail",(0,.62,-.4),(.38,.17,.27),0x356476),
        *((f"eye_{s}",(k*.14,.94,.46),(.074,.088,.035),DARK) for s,k in (("l",-1),("r",1))),
        *((f"wing_{s}",(k*.325,.53,-.01),(.091,.385,.48),0x397280) for s,k in (("l",-1),("r",1))),
        *((f"leg_{s}",(k*.147,.115,.01),(.11,.23,.16),0xAF7049) for s,k in (("l",-1),("r",1))),
    ]


def shell():
    return [("base",(0,.23,0),(.80,.38,.80),0x38456F),
            ("rim",(0,.408,0),(.87,.098,.87),0x7ACBBF),
            ("head",(0,.55,0),(.39,.3,.39),0xB0FAD9),
            ("lid",(0,.65,0),(.84,.24,.84),0x8969BE),
            ("crest",(0,.82,0),(.53,.13,.53),0xBD93D5)]


def beetle():
    boxes=[("body",(0,.35,-.24),(.64,.42,.71),0x365078),
           ("shell",(0,.61,-.3),(.50,.15,.51),0x408CA1),
           ("head",(0,.34,.3),(.45,.32,.4),0x293950)]
    for s,k in (("l",-1),("r",1)):
        boxes.append(("eye_"+s,(k*.128,.373,.50),(.105,.09,.04),GOLD))
        for i,z in enumerate((.34,.075,-.17,-.40)):
            boxes.append((f"leg_{s}{i}",(k*(.41+abs(z)*.2),.16,z),(.39,.14,.12),0x48677A))
    return boxes


def crawler():
    sizes=(.12,.19,.25,.23,.17)
    boxes=[(f"segment{i}",(0,.10+i*.014,.35-i*.15),(w,.13+i*.027,.21),0x6EAB95+i*0x030403) for i,w in enumerate(sizes)]
    boxes.append(("lamp",(0,.164,.47),(.098,.062,.047),0xFECE69))
    return boxes


def firekin():
    return [("body",(0,1.1,0),(.36,.58,.36),0xE77447),
            ("collar",(0,1.46,0),(.67,.14,.67),0xEDBC65),
            ("head",(0,1.75,0),(.50,.45,.5),0xA8584E),
            ("visor",(0,1.79,.255),(.36,.132,.032),0xFFEAC0),
            ("crest",(0,2.067,0),(.26,.26,.26),GOLD),
            *((f"ember{i}",(x,y,z),(.14,.46,.14),0xFFC653)
              for i,(x,y,z) in enumerate(((-.48,.93,.07),(.44,1.1,.19),(.17,.57,-.30),(-.21,.66,.37))))]


def geode():
    return [("base",(0,.19,0),(.65,.38,.74),0x554650),
            ("seam",(0,.42,0),(.76,.11,.73),0xFFA653),
            ("body",(0,.66,0),(.86,.43,.84),0x734950),
            ("shelf",(.08,.931,-.03),(.61,.12,.58),0x955952),
            ("face",(0,.662,.429),(.54,.137,.03),0xFFC966)]


def triad():
    boxes=[("nexus",(0,1.48,0),(.69,1.26,.62),0x344961),
           ("sash",(0,1.68,.016),(.88,.16,.71),0x53A4AD)]
    for i,(x,y) in enumerate(((-.77,2.05),(0,2.44),(.77,2.05))):
        boxes.extend(((f"spire{i}",(x,y,-.04),(.24,.91,.26),0x526088),
                     (f"head{i}",(x,y+.50,.02),(.54,.48,.52),0x435174),
                     (f"light{i}",(x,y+.52,.288),(.33,.102,.018),AQUA)))
    return boxes


def drake():
    """A saw-winged river drake. Side blades and tail rings articulate in flight."""
    boxes=[("body",(0,2.26,0),(2.08,1.57,3.83),0x284457),
           ("breast",(0,2.39,1.17),(1.69,1.20,2.28),0x326A74),
           ("keel",(0,1.67,.04),(.91,.42,2.91),0xDA9863),
           ("neck",(0,2.49,2.83),(.78,.93,2.08),0x386577),
           ("head",(0,2.73,4.24),(1.21,.91,1.43),0x3D7E80),
           ("snout",(0,2.51,5.04),(.79,.43,.5),0xE6AD74)]
    for side,sgn in (("l",-1),("r",1)):
        boxes.extend(((f"eye_{side}",(sgn*.59,2.83,4.53),(.10,.19,.38),0xFFCE65),
                      (f"fin_{side}",(sgn*.48,3.28,3.85),(.17,.68,.26),0xE1A45D),
                      (f"wing_{side}",(sgn*2.50,2.86,-.25),(3.25,.25,1.91),0x447889),
                      (f"tip_{side}",(sgn*4.74,2.86,-1.03),(2.24,.15,1.32),0x75A49F),
                      (f"spur_{side}",(sgn*.77,1.36,-.76),(.39,.75,.49),0x3B5D68)))
    for i in range(5):
        boxes.append((f"tail{i}",(0,2.27,-2.14-i*.91),(.86-i*.12,.72-i*.103,1.12),0x365D70 if i%2==0 else 0x49838B))
    return boxes
