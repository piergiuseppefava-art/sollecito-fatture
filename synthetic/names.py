"""Elenchi per comporre nomi di fantasia. Solo caratteri Latin-1 (vincolo FatturaPA)."""

SURNAMES = [
    "Rota", "Locatelli", "Pesenti", "Gritti", "Milesi", "Carminati", "Ghislandi", "Brambilla",
    "Fumagalli", "Colombo", "Cattaneo", "Bonetti", "Zanetti", "Tognoli", "Pagani", "Mariani",
    "Sala", "Galli", "Ferrari", "Bianchi", "Gaspari", "Rinaldi", "Vezzoli", "Bertoli", "Ghidini",
    "Mazzoleni", "Cortinovis", "Personeni", "Belotti", "Facchinetti", "Pozzoni", "Agazzi",
    "Moretti", "Zambelli", "Previtali", "Lazzarini", "Tironi", "Sangalli", "Nava", "Valsecchi",
    "Bonfanti", "Ravasio", "Arrigoni", "Manzoni", "Cassina", "Signorelli", "Baronchelli",
]  # fmt: skip

FIRST_NAMES = [
    "Marco", "Paolo", "Giulia", "Francesca", "Luca", "Andrea", "Chiara", "Elena", "Stefano",
    "Roberta", "Davide", "Silvia", "Matteo", "Laura", "Simone", "Monica", "Alessandro",
    "Federica", "Giorgio", "Valentina", "Massimo", "Cristina", "Fabio", "Sara", "Daniela",
]  # fmt: skip

# Attività dei clienti di una carpenteria metallica.
SECTORS = [
    "Costruzioni", "Impianti", "Edilizia", "Serramenti", "Meccanica", "Strutture",
    "Prefabbricati", "Montaggi", "Impiantistica", "Coperture", "Macchine Agricole",
    "Automazioni", "Logistica", "Allestimenti", "Termoidraulica", "Facciate",
]  # fmt: skip

ACRONYMS = ["EMME-BI", "C.M.B.", "TECNO-RG", "G.P.", "F.LLI", "EDIL-BG", "SIDER-MT", "OMG"]

# Comuni reali con CAP (indirizzi e nomi delle aziende restano inventati).
CITIES_IT = [
    ("Bergamo", "BG", "24121"), ("Dalmine", "BG", "24044"), ("Treviglio", "BG", "24047"),
    ("Seriate", "BG", "24068"), ("Brescia", "BS", "25121"), ("Lumezzane", "BS", "25065"),
    ("Rovato", "BS", "25038"), ("Milano", "MI", "20121"), ("Monza", "MB", "20900"),
    ("Lecco", "LC", "23900"), ("Como", "CO", "22100"), ("Varese", "VA", "21100"),
    ("Cremona", "CR", "26100"), ("Lodi", "LO", "26900"), ("Mantova", "MN", "46100"),
    ("Piacenza", "PC", "29121"), ("Verona", "VR", "37121"), ("Vicenza", "VI", "36100"),
    ("Padova", "PD", "35121"), ("Treviso", "TV", "31100"), ("Modena", "MO", "41121"),
    ("Reggio Emilia", "RE", "42121"), ("Parma", "PR", "43121"), ("Sondrio", "SO", "23100"),
]  # fmt: skip

PHONE_PREFIX = {
    "BG": "035", "BS": "030", "MI": "02", "MB": "039", "LC": "0341", "CO": "031", "VA": "0332",
    "CR": "0372", "LO": "0371", "MN": "0376", "PC": "0523", "VR": "045", "VI": "0444",
    "PD": "049", "TV": "0422", "MO": "059", "RE": "0522", "PR": "0521", "SO": "0342",
}  # fmt: skip

STREETS = [
    "Via dell'Industria", "Via del Lavoro", "Via Guglielmo Marconi", "Via Enrico Fermi",
    "Via dei Mestieri", "Via Galileo Galilei", "Via Roma", "Via Bergamo", "Via Brescia",
    "Via Alessandro Volta", "Via Artigiani", "Via delle Officine", "Viale Europa",
    "Via dell'Innovazione", "Via San Giovanni Bosco", "Via Leonardo da Vinci",
]  # fmt: skip

FOREIGN = {
    "DE": {
        "surnames": ["Huber", "Wagner", "Bauer", "Maier", "Hofmann", "Brandl"],
        "pattern": "Stahlbau {s} GmbH",
        "cities": [("München", "80331"), ("Augsburg", "86150"), ("Stuttgart", "70173")],
        "street": "Industriestraße",
        "first_names": ["Thomas", "Anna", "Michael", "Sabine"],
    },
    "FR": {
        "surnames": ["Dubois", "Moreau", "Laurent", "Girard", "Roux"],
        "pattern": "Constructions Métalliques {s} SAS",
        "cities": [("Lyon", "69003"), ("Grenoble", "38000"), ("Annecy", "74000")],
        "street": "Rue de l'Industrie",
        "first_names": ["Pierre", "Claire", "Nicolas", "Isabelle"],
    },
}

# Banche di fantasia dei clienti (ABI inventati, solo per formato).
CUSTOMER_BANKS = [
    ("Banca Valle Brembana", "08940"), ("Cassa Rurale di Bassa Bergamasca", "08869"),
    ("Banca Lombarda del Lavoro", "03440"), ("Credito Cooperativo dell'Adda", "08453"),
    ("Banca Popolare dei Colli", "05698"), ("Banca Emiliana di Sviluppo", "05387"),
    ("Banca Veneta Artigiana", "08728"),
]  # fmt: skip

GROUP_SUFFIXES = ["Holding S.p.A.", "Service S.r.l.", "Immobiliare S.r.l."]

# Fornitori della carpenteria (movimenti in uscita estranei ai clienti).
SUPPLIERS = [
    "Acciaierie Valcamonica Nord S.p.A.", "Siderurgica Padana Profilati S.r.l.",
    "Zincheria Bergamasca S.r.l.", "Gas Tecnici Orobici S.r.l.", "Trasporti Sangalli & C. S.n.c.",
    "Utensileria Lombarda S.r.l.", "Vernici Industriali Serio S.r.l.",
    "Bulloneria Centrale S.p.A.",
]  # fmt: skip

# Catalogo delle righe di fattura: descrizione, unità, prezzo min, prezzo max (EUR).
CATALOG = [
    ("Travi HEA {size} S275JR", "KG", "1.05", "1.55"),
    ("Profilati IPE {size} S355JR", "KG", "1.10", "1.65"),
    ("Lamiera da treno sp. {thick} mm", "KG", "0.95", "1.40"),
    ("Carpenteria metallica su disegno cliente - commessa {job}", "KG", "2.80", "4.60"),
    ("Lavorazione taglio e foratura CNC", "ORE", "45.00", "65.00"),
    ("Saldatura strutturale certificata", "ORE", "40.00", "56.00"),
    ("Zincatura a caldo", "KG", "0.45", "0.72"),
    ("Verniciatura a polveri RAL {ral}", "MQ", "12.00", "21.00"),
    ("Montaggio in opera", "ORE", "38.00", "52.00"),
    ("Scale e parapetti su misura", "PZ", "420.00", "2600.00"),
    ("Grigliati elettrosaldati zincati", "MQ", "35.00", "62.00"),
    ("Trasporto con automezzo con gru", "NR", "180.00", "650.00"),
]

CREDIT_NOTE_REASONS = [
    "Reso materiale non conforme",
    "Sconto concordato per ritardo consegna",
    "Rettifica prezzo unitario",
    "Storno per errata fatturazione",
]
