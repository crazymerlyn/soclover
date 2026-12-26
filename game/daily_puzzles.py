"""Hand-crafted verified So Clover! puzzles for Daily Challenge & AI CloverBot."""

import datetime
import random

from .game_logic import POSITIONS, get_edge_words

DAILY_EPOCH = datetime.date(2026, 1, 1)


def _rot_words(n, e, s, w, rotation):
    """Return base (top, right, bottom, left) words so that at `rotation` they face N, E, S, W."""
    # word_at(direction) = words[(DIR_INDEX[direction] - rotation) % 4]
    # Therefore words[(d - rot) % 4] = target[d], i.e. words[k] = target[(k + rot) % 4]
    target = [n, e, s, w]
    return [target[(k + rotation) % 4] for k in range(4)]


def _make_puzzle(pid, title, nw, ne, sw, se, decoy, clues):
    """Build a verified puzzle dict where nw/ne/sw/se are (n_word, e_word, s_word, w_word, rot)."""
    return {
        "id": pid,
        "title": title,
        "cards": {
            "nw": {"card_idx": 0, "words": _rot_words(*nw), "rotation": nw[4]},
            "ne": {"card_idx": 1, "words": _rot_words(*ne), "rotation": ne[4]},
            "sw": {"card_idx": 2, "words": _rot_words(*sw), "rotation": sw[4]},
            "se": {"card_idx": 3, "words": _rot_words(*se), "rotation": se[4]},
        },
        "decoy": list(decoy),
        "clues": dict(clues),
    }


DAILY_PUZZLES = [
    _make_puzzle(
        1, "Coastal Breeze",
        ("SHARK", "SAND", "ANCHOR", "PIZZA", 1),
        ("WHALE", "CRAB", "TIDE", "KELP", 2),
        ("CORAL", "SHELL", "WINE", "PASTA", 3),
        ("DUNES", "OYSTER", "SURF", "PALM", 0),
        ("ROBOT", "VELVET", "COMET", "BANJO"),
        {"n": "OCEAN", "e": "SEAFOOD", "s": "BEACH", "w": "ITALIAN"},
    ),
    _make_puzzle(
        2, "Starlight Express",
        ("SATURN", "COMET", "PLANET", "ENGINE", 2),
        ("NEBULA", "GUITAR", "MOON", "ORBIT", 1),
        ("CLOCK", "STAMP", "FLIGHT", "TICKET", 3),
        ("ANCHOR", "DRUM", "RUNWAY", "CABIN", 0),
        ("PICKLE", "DESERT", "MARBLE", "CACTUS"),
        {"n": "SPACE", "e": "MUSIC", "s": "TRAVEL", "w": "TRAIN"},
    ),
    _make_puzzle(
        3, "Winter Cabin",
        ("FROST", "PINE", "BARK", "CHIMNEY", 0),
        ("BLIZZARD", "CHOCOLATE", "CABIN", "SNOW", 3),
        ("ACORN", "MAPLE", "SLOPE", "EMBER", 1),
        ("OWL", "ESPRESSO", "SKI", "CEDAR", 2),
        ("ANCHOVY", "LASER", "SPHINX", "TUBA"),
        {"n": "WINTER", "e": "HOT", "s": "MOUNTAIN", "w": "FIREPLACE"},
    ),
    _make_puzzle(
        4, "Midnight Mystery",
        ("SHERLOCK", "DAGGER", "SHADOW", "WIZARD", 3),
        ("CLUE", "BAT", "OWL", "POISON", 0),
        ("CASTLE", "GHOST", "JEWEL", "DRAGON", 1),
        ("CRYPT", "VAMPIRE", "CROWN", "KEY", 2),
        ("WAFFLE", "KAYAK", "BANANA", "TENNIS"),
        {"n": "DETECTIVE", "e": "NOCTURNAL", "s": "ROYAL", "w": "MAGIC"},
    ),
    _make_puzzle(
        5, "Sunday Brunch",
        ("WAFFLE", "SYRUP", "BUTTER", "ORANGE", 1),
        ("PANCAKE", "ROAST", "SUGAR", "CREAM", 3),
        ("CRUST", "FLOUR", "CHERRY", "APPLE", 0),
        ("DOUGH", "LATTE", "MANGO", "BERRY", 2),
        ("SUBMARINE", "HELMET", "GALAXY", "TROMBONE"),
        {"n": "BREAKFAST", "e": "COFFEE", "s": "FRUIT", "w": "JUICE"},
    ),
    _make_puzzle(
        6, "Big Top Circus",
        ("CLOWN", "POPCORN", "LION", "TIGER", 2),
        ("ACROBAT", "MAGIC", "TENT", "RING", 0),
        ("BANNER", "STAGE", "DRUM", "ELEPHANT", 1),
        ("TICKET", "WAND", "BUGLE", "PARADE", 3),
        ("GLACIER", "SPINACH", "RADAR", "CHISEL"),
        {"n": "CIRCUS", "e": "ILLUSION", "s": "MARCH", "w": "ZOO"},
    ),
    _make_puzzle(
        7, "Rainforest Canopy",
        ("JAGUAR", "LEAF", "VINE", "WATERFALL", 0),
        ("TOUCAN", "RAIN", "FROG", "BRANCH", 2),
        ("FERN", "MOSS", "CORAL", "MIST", 3),
        ("CANOPY", "THUNDER", "REEF", "RIVER", 1),
        ("TYPEWRITER", "DONUT", "PRISM", "SAXOPHONE"),
        {"n": "JUNGLE", "e": "STORM", "s": "TROPICAL", "w": "WATER"},
    ),
    _make_puzzle(
        8, "Arcade Nostalgia",
        ("PIXEL", "COIN", "MAZE", "LASER", 1),
        ("JOYSTICK", "TIGER", "SCORE", "SPRITE", 0),
        ("ALIEN", "SWORD", "KNIGHT", "SATELLITE", 2),
        ("DRAGON", "PUMA", "SHIELD", "ROBOT", 3),
        ("APRICOT", "TUNDRA", "VIOLIN", "PRETZEL"),
        {"n": "GAMING", "e": "CATS", "s": "MEDIEVAL", "w": "SCIFI"},
    ),
    _make_puzzle(
        9, "Mediterranean Market",
        ("OLIVE", "GARLIC", "BASIL", "LEMON", 3),
        ("GRAPE", "SILK", "FIG", "PEARL", 1),
        ("CEDAR", "HONEY", "ANCHOR", "LIME", 2),
        ("THYME", "VELVET", "HARBOR", "STONE", 0),
        ("MAMMOTH", "METEOR", "BAGPIPE", "SNOWMAN"),
        {"n": "VINEYARD", "e": "FABRIC", "s": "SAILING", "w": "CITRUS"},
    ),
    _make_puzzle(
        10, "Backstage Pass",
        ("GUITAR", "SPOTLIGHT", "CURTAIN", "CHORD", 0),
        ("DRUMS", "ENCORE", "TICKET", "STAGE", 3),
        ("PIANO", "MICROPHONE", "CINEMA", "MELODY", 2),
        ("CELLO", "AUDIENCE", "CAMERA", "VIOLIN", 1),
        ("CACTUS", "TORTOISE", "HAMMER", "GLUE"),
        {"n": "CONCERT", "e": "THEATER", "s": "MOVIE", "w": "SYMPHONY"},
    ),
    _make_puzzle(
        11, "Desert Mirage",
        ("CACTUS", "SCORPION", "OASIS", "PYRAMID", 2),
        ("DUNE", "COPPER", "CAMEL", "SAND", 1),
        ("GOLD", "JEWEL", "CANYON", "SPHINX", 0),
        ("SILVER", "QUARTZ", "CLIFF", "TEMPLE", 3),
        ("PENGUIN", "WAFFLES", "CELLO", "SUBWAY"),
        {"n": "SAHARA", "e": "METAL", "s": "ROCK", "w": "EGYPT"},
    ),
    _make_puzzle(
        12, "Library After Hours",
        ("NOVEL", "QUILL", "INK", "CANDLE", 1),
        ("POETRY", "MAP", "ATLAS", "SCROLL", 2),
        ("OWL", "PAGE", "CLOCK", "LANTERN", 0),
        ("RIDDLE", "COMPASS", "HOURGLASS", "DESK", 3),
        ("LOBSTER", "SURFBOARD", "CARAMEL", "PARACHUTE"),
        {"n": "LITERATURE", "e": "NAVIGATION", "s": "TIME", "w": "STUDY"},
    ),
    _make_puzzle(
        13, "Mountain Expedition",
        ("SUMMIT", "ROPE", "CLIFF", "GLACIER", 3),
        ("PEAK", "EAGLE", "BOULDER", "RIDGE", 1),
        ("CAMPFIRE", "PINE", "BISON", "AVALANCHE", 2),
        ("TENT", "HAWK", "ELK", "SNOW", 0),
        ("ESPRESSO", "VAMPIRE", "TRUMPET", "SUSHI"),
        {"n": "CLIMBING", "e": "BIRDS", "s": "WILDLIFE", "w": "ICE"},
    ),
    _make_puzzle(
        14, "Toy Box Classics",
        ("KITE", "BALLOON", "BLOCK", "YO", 0),
        ("PINWHEEL", "CRAYON", "TOY", "DOLL", 2),
        ("TRAIN", "RIBBON", "PUZZLE", "MARBLE", 1),
        ("ROBOT", "BRUSH", "CHESS", "DICE", 3),
        ("SAUNA", "PEPPERONI", "VOLCANO", "SARDINE"),
        {"n": "WIND", "e": "ART", "s": "GAMES", "w": "ROUND"},
    ),
    _make_puzzle(
        15, "Botanical Garden",
        ("ORCHID", "BEE", "POLLEN", "MINT", 2),
        ("TULIP", "FOUNTAIN", "STEM", "PETAL", 0),
        ("OAK", "MOSS", "ROSE", "BASIL", 3),
        ("WILLOW", "POND", "DAISY", "SAGE", 1),
        ("ASTEROID", "SAXOPHONE", "TURBINE", "BURRITO"),
        {"n": "FLOWERS", "e": "WATER", "s": "GARDEN", "w": "HERBS"},
    ),
    _make_puzzle(
        16, "Harbor Dawn",
        ("LIGHTHOUSE", "GULL", "PIER", "OYSTER", 1),
        ("BEACON", "TIDE", "BOAT", "DOCK", 3),
        ("ANCHOR", "NET", "FOG", "CRAB", 0),
        ("SAIL", "WAVE", "MIST", "CLAM", 2),
        ("MUFFIN", "UNICORN", "BANJO", "TORNADO"),
        {"n": "COAST", "e": "OCEAN", "s": "WEATHER", "w": "SHELLFISH"},
    ),
    _make_puzzle(
        17, "Clockwork Workshop",
        ("GEAR", "HAMMER", "BOLT", "LENS", 0),
        ("SPRING", "BRONZE", "SCREW", "CLOCK", 1),
        ("WIRE", "COPPER", "WRENCH", "PRISM", 3),
        ("CHIP", "STEEL", "PLIERS", "MIRROR", 2),
        ("AVOCADO", "FLAMINGO", "PANCAKE", "PILLOW"),
        {"n": "MECHANICS", "e": "ALLOY", "s": "TOOLS", "w": "OPTICS"},
    ),
    _make_puzzle(
        18, "Sweet Bakery",
        ("CROISSANT", "SUGAR", "OVEN", "VANILLA", 2),
        ("BAGEL", "CARAMEL", "CRUST", "BUTTER", 0),
        ("MUFFIN", "ICING", "CINNAMON", "COCOA", 1),
        ("SCONE", "HONEY", "NUTMEG", "ALMOND", 3),
        ("SUBMARINE", "GIRAFFE", "SHIELD", "ECLIPSE"),
        {"n": "PASTRY", "e": "SWEET", "s": "SPICE", "w": "FLAVOR"},
    ),
    _make_puzzle(
        19, "City Rush",
        ("SUBWAY", "NEON", "TRAFFIC", "ESPRESSO", 1),
        ("TAXI", "SKYSCRAPER", "CROSSWALK", "TOWER", 2),
        ("BICYCLE", "BRICK", "SIREN", "BAGEL", 3),
        ("TRAM", "GLASS", "ALARM", "DONUT", 0),
        ("VOLCANO", "MERMAID", "CACTUS", "ACORN"),
        {"n": "TRANSIT", "e": "BUILDINGS", "s": "EMERGENCY", "w": "MORNING"},
    ),
    _make_puzzle(
        20, "Pirate Cove",
        ("GALLEON", "GOLD", "SKULL", "PARROT", 3),
        ("CANNON", "ISLAND", "FLAG", "CHEST", 0),
        ("COMPASS", "STORM", "PLANK", "MONKEY", 2),
        ("MAP", "REEF", "ANCHOR", "KRAKEN", 1),
        ("TOASTER", "SKI", "THERMOS", "PUDDING"),
        {"n": "PIRATE", "e": "TROPICS", "s": "SHIP", "w": "ANIMALS"},
    ),
    _make_puzzle(
        21, "Summer Camp",
        ("CANOE", "PINE", "ROPE", "MARSHMALLOW", 0),
        ("KAYAK", "FIREFLY", "OWL", "PADDLE", 2),
        ("MOSQUITO", "ACORN", "TENT", "BONFIRE", 1),
        ("FLASHLIGHT", "STAR", "SLEEPING", "CRICKET", 3),
        ("SPHINX", "LASAGNA", "ROBOT", "CROWN"),
        {"n": "BOATING", "e": "NIGHT", "s": "CAMPING", "w": "ROASTING"},
    ),
    _make_puzzle(
        22, "Science Fair",
        ("MAGNET", "CELL", "FLASK", "PRISM", 1),
        ("GRAVITY", "ROCKET", "ATOM", "VOLT", 0),
        (" FOSSIL".strip(), "LENS", "BONE", "LASER", 2),
        ("METEOR", "ORBIT", "CRYSTAL", "SPECTRUM", 3),
        ("PICKLE", "COWBOY", "BALLET", "PRETZEL"),
        {"n": "PHYSICS", "e": "SPACE", "s": "GEOLOGY", "w": "LIGHT"},
    ),
    _make_puzzle(
        23, "Farmstand Morning",
        ("TRACTOR", "CORN", "HAY", "ROOSTER", 2),
        ("BARN", "APPLE", "WHEAT", "PIG", 1),
        ("PUMPKIN", "PEACH", "MILK", "HEN", 3),
        ("RADISH", "PLUM", "CHEESE", "GOAT", 0),
        ("NEBULA", "VAMPIRE", "JOYSTICK", "KARAOKE"),
        {"n": "FARM", "e": "ORCHARD", "s": "DAIRY", "w": "BARNYARD"},
    ),
    _make_puzzle(
        24, "Rainy Sunday",
        ("UMBRELLA", "TEA", "PUDDLE", "SWEATER", 0),
        ("RAINCOAT", "BOOK", "MIST", "SCARF", 3),
        ("THUNDER", "FIRE", "SOUP", "BLANKET", 1),
        ("CLOUD", "CANDLE", "NOODLE", "PILLOW", 2),
        ("SURFBOARD", "TUBA", "SHERIFF", "CANYON"),
        {"n": "RAIN", "e": "COZY", "s": "WARM", "w": "COMFORT"},
    ),
    _make_puzzle(
        25, "Sports Arena",
        ("TENNIS", "GOAL", "NET", "MEDAL", 3),
        ("SOCCER", "WHISTLE", "BALL", "TROPHY", 0),
        ("HOCKEY", "STADIUM", "ICE", "JERSEY", 2),
        ("BASKETBALL", "REFEREE", "PUCK", "HELMET", 1),
        ("CINNAMON", "OCTOPUS", "ORIGAMI", "CAVE"),
        {"n": "RACKET", "e": "OFFICIATING", "s": "WINTERSPORT", "w": "GEAR"},
    ),
    _make_puzzle(
        26, "Medieval Banquet",
        ("CASTLE", "GOBLET", "SWORD", "HARP", 1),
        ("THRONE", "ROAST", "BANNER", "CROWN", 2),
        ("ARMOR", "BREAD", "TORCH", "LUTE", 0),
        ("SHIELD", "WINE", "LANTERN", "FLUTE", 3),
        ("SKATEBOARD", "ESPRESSO", "TELEPHONE", "ZEBRA"),
        {"n": "KINGDOM", "e": "FEAST", "s": "LIGHTING", "w": "MINSTREL"},
    ),
    _make_puzzle(
        27, "Arctic Outpost",
        ("PENGUIN", "ICEBERG", "SLEIGH", "AURORA", 0),
        ("WALRUS", "GLACIER", "FROST", "SNOW", 1),
        ("IGLOO", "WHALE", "MITTENS", "COMET", 3),
        ("SEAL", "NARWHAL", "PARKA", "ECLIPSE", 2),
        ("PINEAPPLE", "GUITAR", "TRACTOR", "VOLCANO"),
        {"n": "POLAR", "e": "FROZEN", "s": "CLOTHING", "w": "SKY"},
    ),
    _make_puzzle(
        28, "Street Food Tour",
        ("TACO", "SALSA", "LIME", "NOODLE", 2),
        ("BURRITO", "CHILI", "GUACAMOLE", "RICE", 0),
        ("GYOZA", "PEPPER", "PRETZEL", "SOUP", 3),
        ("BAO", "GINGER", "CHURRO", "BROTH", 1),
        ("SUBMARINE", "OWL", "PYRAMID", "TELESCOPE"),
        {"n": "MEXICAN", "e": "SPICY", "s": "SNACK", "w": "ASIAN"},
    ),
    _make_puzzle(
        29, "Studio Craft",
        ("CANVAS", "BRUSH", "EASEL", "CLAY", 1),
        ("PALETTE", "NEEDLE", "INK", "CHARCOAL", 3),
        ("SKETCH", "THREAD", "KILN", "MARBLE", 0),
        ("ORIGAMI", "FABRIC", "SCULPTURE", "BRONZE", 2),
        ("HURRICANE", "BACON", "SHARK", "ROCKET"),
        {"n": "PAINTING", "e": "SEWING", "s": "POTTERY", "w": "STATUE"},
    ),
    _make_puzzle(
        30, "Enchanted Forest",
        ("UNICORN", "MUSHROOM", "MOSS", "FAIRY", 0),
        ("DRAGON", "STREAM", "ACORN", "ELF", 2),
        ("TROLL", "BROOK", "WAND", "PIXIE", 3),
        ("GOBLIN", "RIVER", "POTION", "SPRITE", 1),
        ("TOASTER", "SOCCER", "SUITCASE", "AIRPORT"),
        {"n": "MYTHICAL", "e": "CREEK", "s": "FANTASY", "w": "WOODLAND"},
    ),
    _make_puzzle(
        31, "Jazz Lounge",
        ("SAXOPHONE", "VINYL", "VELVET", "ESPRESSO", 2),
        ("TRUMPET", "NEON", "PIANO", "COCKTAIL", 0),
        ("BASS", "MIDNIGHT", "DRUM", "LATTE", 1),
        ("TROMBONE", "MOON", "CHORD", "MOCHA", 3),
        ("HAMSTER", "CACTUS", "HELMET", "GLACIER"),
        {"n": "BRASS", "e": "NIGHTLIFE", "s": "RHYTHM", "w": "CAFE"},
    ),
    _make_puzzle(
        32, "Detective Desk",
        ("MAGNIFIER", "PASSPORT", "FILE", "BADGE", 3),
        ("FINGERPRINT", "ALIBI", "SAFE", "STAMP", 1),
        ("CIPHER", "SUSPECT", "LOCK", "SIREN", 0),
        ("CLUE", "WITNESS", "KEY", "HANDCUFF", 2),
        ("PANCAKE", "FLAMINGO", "BANANA", "SURF"),
        {"n": "EVIDENCE", "e": "TRIAL", "s": "SECURITY", "w": "POLICE"},
    ),
    _make_puzzle(
        33, "Autumn Harvest",
        ("PUMPKIN", "CIDER", "SCARECROW", "MAPLE", 1),
        ("SQUASH", "SWEATER", "HAY", "OAK", 2),
        ("CORN", "SCARF", "PIE", "BIRCH", 0),
        ("GOURD", "BOOTS", "NUTMEG", "ASPEN", 3),
        ("DOLPHIN", "LASER", "PYRAMID", "SUBWAY"),
        {"n": "FALL", "e": "APPAREL", "s": "THANKSGIVING", "w": "TREES"},
    ),
    _make_puzzle(
        34, "Space Station",
        ("ASTRONAUT", "ORBIT", "DOCK", "SOLAR", 0),
        ("CAPSULE", "ZERO", "PROBE", "MOON", 3),
        ("ROVER", "GRAVITY", "SIGNAL", "MARS", 2),
        ("HELMET", "VACUUM", "RADAR", "VENUS", 1),
        ("CHERRY", "PIRATE", "PILLOW", "VIOLIN"),
        {"n": "COSMOS", "e": "WEIGHTLESS", "s": "COMMUNICATION", "w": "PLANETS"},
    ),
    _make_puzzle(
        35, "Sushi Bar",
        ("SALMON", "CHOPSTICK", "GINGER", "MATCHA", 2),
        ("TUNA", "BAMBOO", "WASABI", "SAKE", 1),
        ("RICE", "LANTERN", "SOY", "TEAPOT", 0),
        ("AVOCADO", "KOTO", "TEMPURA", "RAMEN", 3),
        ("CAVERN", "TRICYCLE", "MOOSE", "TROPHY"),
        {"n": "FISH", "e": "JAPAN", "s": "CONDIMENT", "w": "TEA"},
    ),
    _make_puzzle(
        36, "Thunderstorm",
        ("LIGHTNING", "GUST", "UMBRELLA", "RAIN", 1),
        ("THUNDER", "PUDDLE", "STORM", "CLOUD", 0),
        ("SIREN", "FLOOD", "FLASHLIGHT", "DRIZZLE", 3),
        ("RADAR", "RIVER", "CANDLE", "MIST", 2),
        ("CUPCAKE", "GIRAFFE", "CROWN", "BANJO"),
        {"n": "WEATHER", "e": "WATER", "s": "POWEROUT", "w": "PRECIPITATION"},
    ),
    _make_puzzle(
        37, "Carnival Night",
        ("FERRIS", "COTTON", "MASK", "FIREWORKS", 3),
        ("CAROUSEL", "TICKET", "PARADE", "SPARKLER", 2),
        ("BALLOON", "PRIZE", "CONFETTI", "LANTERN", 0),
        ("CLOWN", "POPCORN", "STREAMER", "TORCH", 1),
        ("ANCHOR", "IGLOO", "FOSSIL", "BROCCOLI"),
        {"n": "RIDES", "e": "FAIRGROUND", "s": "PARTY", "w": "LIGHTS"},
    ),
    _make_puzzle(
        38, "Italian Trattoria",
        ("PASTA", "BASIL", "OLIVE", "ESPRESSO", 0),
        ("PIZZA", "MOZZARELLA", "GARLIC", "TIRAMISU", 1),
        ("RISOTTO", "PARMESAN", "WINE", "GELATO", 2),
        ("GNOCCHI", "RICOTTA", "VINEGAR", "CANNOLI", 3),
        ("BLIZZARD", "ASTEROID", "HAMMOCK", "KOALA"),
        {"n": "ITALY", "e": "CHEESE", "s": "DINNER", "w": "DESSERT"},
    ),
    _make_puzzle(
        39, "Treehouse Club",
        ("LADDER", "BIRD", "ACORN", "COMIC", 2),
        ("BRANCH", "SQUIRREL", "LEAF", "FLASHLIGHT", 0),
        ("ROPE", "CHIPMUNK", "BINOCULARS", "SNACK", 1),
        ("PULLEY", "OWL", "COMPASS", "COOKIES", 3),
        ("SPHINX", "SUBMARINE", "VOLCANO", "TROMBONE"),
        {"n": "TREE", "e": "WOODS", "s": "EXPLORE", "w": "TREATS"},
    ),
    _make_puzzle(
        40, "Museum Vault",
        ("MUMMY", "GOLD", "SCROLL", "FOSSIL", 1),
        ("PHARAOH", "MARBLE", "RELIC", "AMBER", 3),
        ("STATUE", "DIAMOND", "CROWN", "DINO", 0),
        ("VASE", "EMERALD", "SCEPTER", "BONE", 2),
        ("WAFFLE", "BICYCLE", "THUNDER", "PENGUIN"),
        {"n": "EGYPT", "e": "GEMS", "s": "ARTIFACT", "w": "PREHISTORIC"},
    ),
    _make_puzzle(
        41, "Ocean Trench",
        ("SUBMARINE", "CORAL", "ANCHOR", "KELP", 0),
        ("DIVER", "OCTOPUS", "TRENCH", "PEARL", 2),
        ("SONAR", "SQUID", "SHIPWRECK", "OYSTER", 3),
        ("TORPEDO", "JELLYFISH", "TREASURE", "CRAB", 1),
        ("MUFFIN", "CAMEL", "PIANO", "TORNADO"),
        {"n": "DEEPSEA", "e": "CREATURES", "s": "SUNKEN", "w": "REEF"},
    ),
    _make_puzzle(
        42, "Newspaper Room",
        ("HEADLINE", "CAMERA", "INK", "COFFEE", 3),
        ("EDITOR", "FLASH", "PAPER", "TEAPOT", 0),
        ("BYLINE", "PRESS", "COLUMN", "DONUT", 2),
        ("REPORTER", "TYPEWRITER", "SCOOP", "BAGEL", 1),
        ("CACTUS", "MERMAID", "GLACIER", "KRAKEN"),
        {"n": "JOURNALISM", "e": "PRINTING", "s": "ARTICLE", "w": "BREAKFAST"},
    ),
    _make_puzzle(
        43, "Wizard Tower",
        ("CAULDRON", "OWL", "BROOM", "SPELL", 1),
        ("POTION", "CRYSTAL", "ROBE", "RUNE", 2),
        ("WAND", "DRAGON", "HAT", "SCROLL", 0),
        ("STAFF", "PHOENIX", "CLOAK", "GRIMOIRE", 3),
        ("TRACTOR", "SUSHI", "SANDAL", "SOCCER"),
        {"n": "ALCHEMY", "e": "FAMILIAR", "s": "ATTIRE", "w": "MAGIC"},
    ),
    _make_puzzle(
        44, "Mountain Village",
        ("CHALET", "CHEESE", "GOAT", "BELL", 2),
        ("CABLECAR", "FONDUE", "ALPACA", "CLOCK", 3),
        ("SKI", "CHOCOLATE", "TRAIL", "CHIME", 0),
        ("SLED", "COCOA", "PINE", "TOWER", 1),
        ("LOBSTER", "ROBOT", "PYRAMID", "BANANA"),
        {"n": "ALPS", "e": "SWISS", "s": "SLOPES", "w": "SOUND"},
    ),
    _make_puzzle(
        45, "Sunday Garden",
        ("SUNFLOWER", "LADYBUG", "SOIL", "WATERCAN", 0),
        ("DAISY", "BUTTERFLY", "SEED", "HOSE", 1),
        ("TULIP", "BEE", "SHOVEL", "SPRINKLER", 2),
        ("ROSE", "ANT", "RAKE", "POND", 3),
        ("SATELLITE", "VAMPIRE", "PRETZEL", "CELLO"),
        {"n": "BLOOM", "e": "INSECTS", "s": "GARDENING", "w": "WATERING"},
    ),
]


def get_daily_puzzle(target_date=None):
    """Return deterministic daily puzzle data for the given date (defaults to UTC today)."""
    if target_date is None:
        target_date = datetime.date.today()
    days_since = (target_date - DAILY_EPOCH).days
    idx = days_since % len(DAILY_PUZZLES)
    puzzle = DAILY_PUZZLES[idx]

    pool_cards = [
        {"idx": puzzle["cards"][pos]["card_idx"], "words": list(puzzle["cards"][pos]["words"])}
        for pos in POSITIONS
    ]
    pool_cards.append({"idx": 4, "words": list(puzzle["decoy"])})

    rng = random.Random(f"soclover-daily-{target_date.isoformat()}")
    rng.shuffle(pool_cards)

    return {
        "date_str": target_date.isoformat(),
        "puzzle_number": max(1, days_since + 1),
        "puzzle": puzzle,
        "arrangement": puzzle["cards"],
        "edges": get_edge_words(puzzle["cards"]),
        "pool_cards": pool_cards,
    }


def build_bot_clover_data(puzzle):
    """Build Clover.data JSON payload from a verified DAILY_PUZZLES entry."""
    pool_cards = [
        {"idx": puzzle["cards"][pos]["card_idx"], "words": list(puzzle["cards"][pos]["words"])}
        for pos in POSITIONS
    ]
    pool_cards.append({"idx": 4, "words": list(puzzle["decoy"])})
    rng = random.Random()
    rng.shuffle(pool_cards)
    return {
        "arrangement": {pos: dict(puzzle["cards"][pos]) for pos in POSITIONS},
        "clues": dict(puzzle["clues"]),
        "cards": pool_cards,
        "puzzle_id": puzzle["id"],
    }
