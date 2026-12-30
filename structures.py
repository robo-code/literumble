# This Python file uses the following encoding: utf-8
import datetime
import json
import logging
import math
import pickle
import zlib

from google.appengine.ext import db


def fmt(v):
    """Render score-column floats with two-decimal precision; ``str`` otherwise."""
    if isinstance(v, float):
        if v != v:
            return "nan"
        return "%.2f" % v
    return str(v)


rolling_battle_cap = 10000 // 2  # n_eff cap; matches the upload-handler rolling window

prior_var = 16.0
prior_battles = 3.0


def pairing_ci(scoreset):
    """95% CI half-width on a pairing's APS, or None until it has >= 1 battle."""
    battles = _battles(scoreset)
    if battles < 1:
        return None
    return 1.96 * math.sqrt(pairing_var(scoreset, battles) / min(battles, rolling_battle_cap))


def pairing_var(scoreset, battles=None):
    """Per-battle APS variance, shrunk toward the prior so it is never 0."""
    var = getattr(scoreset, "Var_APS", -1.0)
    if var is None or var < 0:
        return prior_var
    if battles is None:
        battles = _battles(scoreset)
    return shrink_var(var, max(0, min(battles, rolling_battle_cap) - 1))


def shrink_var(var, n):
    """``var`` from ``n`` battles shrunk toward the prior; plain arithmetic so it
    also takes numpy arrays (BatchRankings)."""
    return (prior_battles * prior_var + n * var) / (prior_battles + n)


def _battles(scoreset):
    try:
        return int(scoreset.Battles)
    except (TypeError, ValueError, AttributeError):
        return 0


def load_blob(blob, default):
    """Decompress and unpickle a Datastore Blob, returning ``default`` on failure.

    ``encoding='latin1'`` lets Py2-pickled str attributes round-trip into Py3.
    """
    if blob is None:
        return default
    try:
        return pickle.loads(zlib.decompress(blob), encoding='latin1')
    except Exception as e:
        logging.error("load_blob failed: %s", e)
        return default

total = "TOTAL"
participants = "PARTICIPANTS"
sync = "SYNCHRONIZE"
allowed_clients = ["1.12.0", "1.13.0", "1.14.0"]
allowed_versions = ["1"]

global_dict = {}

_UNSAFE_CHARS = set('<>"\'&\\`')


def unsafe_name(s):
    """True if s holds markup, quote or control characters (a trailing newline is allowed)."""
    s = s.rstrip("\r\n")
    return any(c in _UNSAFE_CHARS or ord(c) < 32 or ord(c) == 127 for c in s)


TIME_FMT = "%Y-%m-%d %H:%M:%S"


def utcnow():
    return datetime.datetime.now(datetime.timezone.utc).replace(tzinfo=None)


def now_str():
    return utcnow().strftime(TIME_FMT)


def utc_from_ms(ms):
    return datetime.datetime.fromtimestamp(int(ms) / 1e3, datetime.timezone.utc).replace(tzinfo=None)

class ScoreSet:
    def __init__ (self, name = "", aps = 0.0, min_aps = 100.0, survival = 0.0, battles = 0, lastUpload = None):
        self.Name = name
        self.APS = aps
        self.Min_APS = min_aps
        self.Survival = survival
        self.Battles = battles
        self.LastUpload = lastUpload or now_str()
        self.KNNPBI = 0
        self.NPP = -1
        self.Alive = True
        self.Var_APS = -1.0
        self.BulletDamage = None  # mean uploaded bullet damage per battle; None = never uploaded
        self.BD_Battles = 0       # own count: older battles predate recording it

class LiteBot:
    def __init__ (self, bot = None, loadDict = None):
        if bot is not None:
            self.Name = bot.Name
            self.Battles = bot.Battles
            self.Pairings = bot.Pairings
            self.APS = bot.APS
            self.Survival = bot.Survival
            self.PL = bot.PL
            self.VoteScore = bot.VoteScore
            self.Rumble = bot.Rumble
            self.LastUpload = bot.LastUpload
            self.Active = bot.Active
            self.ANPP = bot.ANPP
            self.APS_CI = getattr(bot, "APS_CI", -1.0)
            self.Uploaders = bot.__dict__.get("Uploaders",[])

        if loadDict is not None:
            self.__dict__.update(loadDict)

#class Uploader(db.Model):
#    #NC = db.StringProperty() --> key_name
#    Name = db.StringProperty(indexed = False)
#    Client = db.StringProperty(indexed = False)
#    LastUpload = db.DateTimeProperty(indexed = False)
#    TotalUploads = db.IntegerProperty(indexed = False)
class User:
    def __init__(self,name,total=1,latest=None):
        self.name = name
        self.total = total
        self.latest = latest or now_str()

class Rumble(db.Model):
    #NRFTM = db.StringProperty() --> key_name
    Teams = db.BooleanProperty(indexed = False)
    Melee = db.BooleanProperty(indexed = False)
    MeleeSize = db.IntegerProperty(indexed = False)
    Rounds = db.IntegerProperty(indexed = False)
    Field = db.StringProperty(indexed = False)
    HideNames = db.BooleanProperty(indexed = False, default = False)
    ClearData = db.BooleanProperty(indexed = False, default = False)
    Name = db.StringProperty(indexed = False) # key_name
    TotalUploads = db.IntegerProperty(indexed = False)
    Participants = db.StringListProperty(indexed = False)
    AvgBattles = db.FloatProperty(indexed = False, default = 0.0)
    LastUpload = db.StringProperty(indexed = False)
    PriorityBattles = db.BooleanProperty(indexed = False, default = True)
    BatchScoresAccurate = db.BooleanProperty(default = False)
    Uploaders = db.BlobProperty(indexed = False, default = db.Blob(zlib.compress(pickle.dumps({}))))

default_flag_map = "FLAGMAP"
allowed_flags = set(['ABW', 'AFG', 'AGO', 'AIA', 'ALA', 'ALB', 'AND', 'ARE',
                     'ARG', 'ARM', 'ASM', 'ATA', 'ATF', 'ATG', 'AUS', 'AUT',
                     'AZE', 'ANK', 'BDI', 'BEL', 'BLR', 'BRA', 'CAN', 'CHE', 'CHN',
                     'CZE', 'DEU', 'ESP', 'FIN', 'FRA', 'GBR', 'GRC', 'HUN',
                     'IND', 'IRL', 'ITA', 'JPN', 'KOR', 'LTU', 'LVA', 'MAN', 'NLD',
                     'NOR', 'NZL', 'POL', 'PRT', 'RUS', 'SGP', 'SRB', 'SWE',
                     'SVK', 'THA', 'TUN', 'TUR', 'USA', 'VEN', 'WIKI', 'ZAF'])

class FlagMap(db.Model):
    #key_name is ALWAYS FLAGMAP
    InternalMap = db.BlobProperty(indexed = False, default = db.Blob(zlib.compress(pickle.dumps({}))))



# USAGE:
#    header(Title, PageTitleHeader, dark)
_html_header_tmpl = """<!DOCTYPE html><html><head><meta charset="utf-8"><title>LiteRumble - %s</title><link rel="stylesheet" type="text/css" media="all" href="style.css" /></head><body%s><h3>%s</h3>"""


def header(title, page_header, dark=False):
    """Render the page header, adding a ``dark`` body class when requested."""
    cls = ' class="dark"' if dark else ''
    return _html_header_tmpl % (title, cls, page_header)


def home_link(text="LiteRumble", dark=False):
    """A link back to the home page, preserving the dark theme when active."""
    href = "/?theme=dark" if dark else "/"
    return '<a href="' + href + '">' + text + '</a>'


country_lookup = {
 "NONE" : "Unknown",
 "MAN" : "Unknown",
 "WIKI": "Unknown",
 "AFG" : "Afghanistan",
 "AGO" : "Angola",
 "AIA" : "Anguilla",
 "ALA" : "Åland Islands",
 "ALB" : "Albania",
 "AND" : "Andorra",
 "ARE" : "United Arab Emirates",
 "ARG" : "Argentina",
 "ARM" : "Armenia",
 "ASM" : "American Samoa",
 "ATA" : "Antarctica",
 "ATF" : "French Southern and Antarctic Lands",
 "ATG" : "Antigua and Barbuda",
 "AUS" : "Australia",
 "AUT" : "Austria",
 "AZE" : "Azerbaijan",
 "BDI" : "Burundi",
 "BEL" : "Belgium",
 "BEN" : "Benin",
 "BES" : "Caribbean Netherlands",
 "BFA" : "Burkina Faso",
 "BGD" : "Bangladesh",
 "BGR" : "Bulgaria",
 "BHR" : "Bahrain",
 "BHS" : "The Bahamas",
 "BIH" : "Bosnia and Herzegovina",
 "BLM" : "Saint Barthélemy",
 "BLR" : "Belarus",
 "BLZ" : "Belize",
 "BMU" : "Bermuda",
 "BOL" : "Bolivia",
 "BRA" : "Brazil",
 "BRB" : "Barbados",
 "BRN" : "Brunei",
 "BTN" : "Bhutan",
 "BVT" : "Bouvet Island",
 "BWA" : "Botswana",
 "CAF" : "Central African Republic",
 "CAN" : "Canada",
 "CCK" : "Cocos Islands",
 "CHE" : "Switzerland",
 "CHL" : "Chile",
 "CHN" : "China",
 "CIV" : "Côte d'Ivoire",
 "CMR" : "Cameroon",
 "COD" : "Democratic Republic of the Congo",
 "COG" : "Republic of the Congo",
 "COK" : "Cook Islands",
 "COL" : "Colombia",
 "COM" : "Comoros",
 "CPV" : "Cape Verde",
 "CRI" : "Costa Rica",
 "CUB" : "Cuba",
 "CUW" : "Curaçao",
 "CXR" : "Christmas Island",
 "CYM" : "Cayman Islands",
 "CYP" : "Cyprus",
 "CZE" : "Czech Republic",
 "DEU" : "Germany",
 "DJI" : "Djibouti",
 "DMA" : "Dominica",
 "DNK" : "Denmark",
 "DOM" : "Dominican Republic",
 "DZA" : "Algeria",
 "ECU" : "Ecuador",
 "EGY" : "Egypt",
 "ERI" : "Eritrea",
 "ESH" : "Western Sahara",
 "ESP" : "Spain",
 "EST" : "Estonia",
 "ETH" : "Ethiopia",
 "FIN" : "Finland",
 "FJI" : "Fiji",
 "FLK" : "Falkland Islands",
 "FRA" : "France",
 "FRO" : "Faroe Islands",
 "FSM" : "Federated States of Micronesia",
 "GAB" : "Gabon",
 "GBR" : "United Kingdom",
 "GEO" : "Georgia",
 "GGY" : "Guernsey",
 "GHA" : "Ghana",
 "GIB" : "Gibraltar",
 "GIN" : "Guinea",
 "GLP" : "Guadeloupe",
 "GMB" : "Gambia",
 "GNB" : "Guinea-Bissau",
 "GNQ" : "Equatorial Guinea",
 "GRC" : "Greece",
 "GRD" : "Grenada",
 "GRL" : "Greenland",
 "GTM" : "Guatemala",
 "GUF" : "French Guiana",
 "GUM" : "Guam",
 "GUY" : "Guyana",
 "HKG" : "Hong Kong",
 "HMD" : "Heard Island and McDonald Islands",
 "HND" : "Honduras",
 "HRV" : "Croatia",
 "HTI" : "Haiti",
 "HUN" : "Hungary",
 "IDN" : "Indonesia",
 "IMN" : "Isle of Man",
 "IND" : "India",
 "IOT" : "British Indian Ocean Territory",
 "IRL" : "Republic of Ireland",
 "IRN" : "Iran",
 "IRQ" : "Iraq",
 "ISL" : "Iceland",
 "ISR" : "Israel",
 "ITA" : "Italy",
 "JAM" : "Jamaica",
 "JEY" : "Jersey",
 "JOR" : "Jordan",
 "JPN" : "Japan",
 "KAZ" : "Kazakhstan",
 "KEN" : "Kenya",
 "KGZ" : "Kyrgyzstan",
 "KHM" : "Cambodia",
 "KIR" : "Kiribati",
 "KNA" : "Saint Kitts and Nevis",
 "KOR" : "South Korea",
 "KWT" : "Kuwait",
 "LAO" : "Laos",
 "LBN" : "Lebanon",
 "LBR" : "Liberia",
 "LBY" : "Libya",
 "LCA" : "Saint Lucia",
 "LIE" : "Liechtenstein",
 "LKA" : "Sri Lanka",
 "LSO" : "Lesotho",
 "LTU" : "Lithuania",
 "LUX" : "Luxembourg",
 "LVA" : "Latvia",
 "MAC" : "Macau",
 "MAF" : "Collectivity of Saint Martin",
 "MAR" : "Morocco",
 "MCO" : "Monaco",
 "MDA" : "MoldovaMoldova, Republic of",
 "MDG" : "Madagascar",
 "MDV" : "Maldives",
 "MEX" : "Mexico",
 "MHL" : "Marshall Islands",
 "MKD" : "Macedonia",
 "MLI" : "Mali",
 "MLT" : "Malta",
 "MMR" : "Myanmar",
 "MNE" : "Montenegro",
 "MNG" : "Mongolia",
 "MNP" : "Northern Mariana Islands",
 "MOZ" : "Mozambique",
 "MRT" : "Mauritania",
 "MSR" : "Montserrat",
 "MTQ" : "Martinique",
 "MUS" : "Mauritius",
 "MWI" : "Malawi",
 "MYS" : "Malaysia",
 "MYT" : "Mayotte",
 "NAM" : "Namibia",
 "NCL" : "New Caledonia",
 "NER" : "Niger",
 "NFK" : "Norfolk Island",
 "NGA" : "Nigeria",
 "NIC" : "Nicaragua",
 "NIU" : "Niue",
 "NLD" : "Netherlands",
 "NOR" : "Norway",
 "NPL" : "Nepal",
 "NRU" : "Nauru",
 "NZL" : "New Zealand",
 "OMN" : "Oman",
 "PAK" : "Pakistan",
 "PAN" : "Panama",
 "PCN" : "Pitcairn IslandsPitcairn",
 "PER" : "Peru",
 "PHL" : "Philippines",
 "PLW" : "Palau",
 "PNG" : "Papua New Guinea",
 "POL" : "Poland",
 "PRI" : "Puerto Rico",
 "PRK" : "North Korea",
 "PRT" : "Portugal",
 "PRY" : "Paraguay",
 "PSE" : "Palestine",
 "PYF" : "French Polynesia",
 "QAT" : "Qatar",
 "REU" : "Réunion",
 "ROU" : "Romania",
 "RUS" : "Russia",
 "RWA" : "Rwanda",
 "SAU" : "Saudi Arabia",
 "SDN" : "Sudan",
 "SEN" : "Senegal",
 "SGP" : "Singapore",
 "SGS" : "South Georgia and the South Sandwich Islands",
 "SHN" : "Saint Helena, Ascension and Tristan da Cunha",
 "SJM" : "Svalbard and Jan Mayen",
 "SLB" : "Solomon Islands",
 "SLE" : "Sierra Leone",
 "SLV" : "El Salvador",
 "SMR" : "San Marino",
 "SOM" : "Somalia",
 "SPM" : "Saint Pierre and Miquelon",
 "SRB" : "Serbia",
 "SSD" : "South Sudan",
 "STP" : "São Tomé and Príncipe",
 "SUR" : "Suriname",
 "SVK" : "Slovakia",
 "SVN" : "Slovenia",
 "SWE" : "Sweden",
 "SWZ" : "Swaziland",
 "SXM" : "Sint Maarten",
 "SYC" : "Seychelles",
 "SYR" : "Syria",
 "TCA" : "Turks and Caicos Islands",
 "TCD" : "Chad",
 "TGO" : "Togo",
 "THA" : "Thailand",
 "TJK" : "Tajikistan",
 "TKL" : "Tokelau",
 "TKM" : "Turkmenistan",
 "TLS" : "East Timor",
 "TON" : "Tonga",
 "TTO" : "Trinidad and Tobago",
 "TUN" : "Tunisia",
 "TUR" : "Turkey",
 "TUV" : "Tuvalu",
 "TWN" : "Taiwan",
 "TZA" : "Tanzania",
 "UGA" : "Uganda",
 "UKR" : "Ukraine",
 "UMI" : "United States Minor Outlying Islands",
 "URY" : "Uruguay",
 "USA" : "United States",
 "UZB" : "Uzbekistan",
 "VAT" : "Vatican City",
 "VCT" : "Saint Vincent and the Grenadines",
 "VEN" : "Venezuela",
 "VGB" : "British Virgin Islands",
 "VIR" : "United States Virgin Islands",
 "VNM" : "Vietnam",
 "VUT" : "Vanuatu",
 "WLF" : "Wallis and Futuna",
 "WSM" : "Samoa",
 "YEM" : "Yemen",
 "ZAF" : "South Africa",
 "ZMB" : "Zambia",
 "ZWE" : "Zimbabwe"
}


def _selfcheck():
    assert utc_from_ms(86400000) == datetime.datetime(1970, 1, 2)
    assert unsafe_name('a<b') and unsafe_name('a\tb') and not unsafe_name('pkg.Bot 1.0a\n')
    class S: pass
    def s(b, v):
        x = S(); x.Battles = b; x.Var_APS = v; return x
    assert pairing_ci(s(0, -1.0)) is None
    lucky = pairing_ci(s(3, 0.0))
    assert lucky > 0, lucky
    assert lucky > pairing_ci(s(30, 0.0))
    assert abs(pairing_var(s(500, 400.0)) - 400.0) < 5.0


if __name__ == "__main__":
    _selfcheck()
    print("structures selfcheck OK")
