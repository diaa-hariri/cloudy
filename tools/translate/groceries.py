"""Everyday products of a shopping list in the three languages (D-216).

One or two words give a language model too little to go on: "dates", "raisin" or "avocat" came back as another product.
What is on this list is answered from it, at once and always the same; everything else goes to the model. A line is one
product: English | French | Arabic, the usual form first, then its singular, then other names and spellings."""

from __future__ import annotations

import re
import unicodedata

LINES = """
apples, apple | pommes, pomme | تفاح, تفاحة
bananas, banana | bananes, banane | موز, موزة
oranges, orange | oranges, orange | برتقال, برتقالة
lemons, lemon | citrons, citron | ليمون, ليمونة, حامض
limes, lime | citrons verts, citron vert | ليمون أخضر, لايم
grapes, grape | raisins, raisin, raisins frais | عنب
raisins, raisin | raisins secs, raisin sec | زبيب
dates, date | dattes, datte | تمر, تمور, بلح
figs, fig | figues, figue | تين
peaches, peach | pêches, pêche | دراق, خوخ
apricots, apricot | abricots, abricot | مشمش
plums, plum | prunes, prune | برقوق
prunes, prune | pruneaux, pruneau | برقوق مجفف
pears, pear | poires, poire | كمثرى, إجاص, نجاص
cherries, cherry | cerises, cerise | كرز
strawberries, strawberry | fraises, fraise | فراولة, فريز
raspberries, raspberry | framboises, framboise | توت العليق
blueberries, blueberry | myrtilles, myrtille | توت أزرق
watermelon, watermelons | pastèque, pastèques | بطيخ أحمر, بطيخ
melon, melons | melon, melons | شمام, بطيخ أصفر
pineapple, pineapples | ananas | أناناس
mangoes, mango, mangos | mangues, mangue | مانجو, مانغو
kiwis, kiwi | kiwis, kiwi | كيوي
pomegranates, pomegranate | grenades, grenade | رمان
avocados, avocado | avocats, avocat | أفوكادو
tomatoes, tomato | tomates, tomate | طماطم, بندورة
cherry tomatoes | tomates cerises | طماطم كرزية, بندورة كرزية
cucumbers, cucumber | concombres, concombre | خيار, خيارة
potatoes, potato | pommes de terre, pomme de terre, patates | بطاطس, بطاطا
sweet potatoes, sweet potato | patates douces, patate douce | بطاطا حلوة
onions, onion | oignons, oignon, ognons | بصل, بصلة
garlic | ail | ثوم, توم
leeks, leek | poireaux, poireau | كراث
carrots, carrot | carottes, carotte | جزر
courgettes, courgette, zucchini, zucchinis | courgettes, courgette | كوسا, كوسى
aubergines, aubergine, eggplants, eggplant | aubergines, aubergine | باذنجان
peppers, pepper, bell peppers | poivrons, poivron | فليفلة, فلفل حلو, فلفل رومي
lettuce | laitue, laitues | خس
salad | salade | سلطة
spinach | épinards, épinard | سبانخ
cabbage, cabbages | chou, choux | ملفوف, كرنب
cauliflower, cauliflowers | chou-fleur, choux-fleurs | قرنبيط, زهرة
broccoli | brocoli, brocolis | بروكلي
mushrooms, mushroom | champignons, champignon | فطر
corn, sweetcorn | maïs | ذرة
green beans | haricots verts | فاصوليا خضراء, لوبياء خضراء
peas | petits pois | بازلاء, بازيلا
okra | gombos, gombo | بامية, بامية
radishes, radish | radis | فجل
beetroot, beets, beet | betteraves, betterave | شمندر
parsley | persil | بقدونس
coriander, cilantro | coriandre | كزبرة
mint | menthe | نعناع, نعنع
basil | basilic | ريحان, حبق
thyme | thym | زعتر بري
ginger | gingembre | زنجبيل
bread | pain, pains | خبز
flour | farine | طحين, دقيق
yeast | levure | خميرة
baking powder | poudre à lever, levure chimique | بيكنغ بودر, بيكنج بودر
sugar | sucre | سكر
salt | sel | ملح
black pepper | poivre noir, poivre | فلفل أسود
rice | riz | أرز, رز
pasta | pâtes | معكرونة, باستا
bulgur, bulgur wheat | boulgour | برغل
couscous | couscous | كسكس, كسكسي
semolina | semoule | سميد
oats | flocons d'avoine | شوفان
lentils | lentilles | عدس
chickpeas | pois chiches | حمص حب
broad beans, fava beans | fèves | فول
kidney beans | haricots rouges | فاصوليا حمراء
tahini | tahini, tahin | طحينة
honey | miel | عسل
jam | confiture, confitures | مربى
olive oil | huile d'olive | زيت زيتون, زيت الزيتون
sunflower oil | huile de tournesol | زيت دوار الشمس, زيت عباد الشمس
vinegar | vinaigre | خل
mustard | moutarde | خردل
olives | olives | زيتون
milk | lait | حليب, لبن حليب
butter | beurre | زبدة
cheese | fromage, fromages | جبن, جبنة
cream | crème | قشطة, كريمة
yogurt, yoghurt, yogurts | yaourt, yogourt, yaourts | زبادي
eggs, egg | œufs, œuf | بيض, بيضة
meat | viande | لحم, لحمة
minced meat, ground meat | viande hachée | لحم مفروم, لحمة مفرومة
beef | bœuf | لحم بقر, لحم بقري
lamb | agneau | لحم غنم, لحم خروف
chicken | poulet, poulets | دجاج, فراخ
chicken breasts, chicken breast | blancs de poulet, blanc de poulet, poitrine de poulet | صدور دجاج, صدر دجاج
fish | poisson, poissons | سمك
salmon | saumon | سلمون
tuna | thon | تونة, تونا
shrimp, prawns | crevettes | روبيان, قريدس, جمبري
almonds, almond | amandes, amande | لوز
walnuts, walnut | noix | جوز, عين الجمل
hazelnuts, hazelnut | noisettes, noisette | بندق
pistachios, pistachio | pistaches, pistache | فستق حلبي, فستق
peanuts, peanut | cacahuètes, cacahuète | فول سوداني
cashews, cashew nuts | noix de cajou | كاجو
chocolate | chocolat | شوكولاتة, شوكولا
biscuits, cookies | biscuits | بسكويت
crisps, potato chips | chips | رقائق بطاطس, شيبس
ice cream | glace, glaces | بوظة, آيس كريم, مثلجات
water | eau | ماء, مياه, مي
sparkling water | eau gazeuse, eau pétillante | مياه غازية
coffee | café | قهوة
tea | thé | شاي
juice | jus | عصير
orange juice | jus d'orange | عصير برتقال
nappies, diapers | couches | حفاضات, حفاظات
baby wipes, wet wipes | lingettes | مناديل مبللة
toilet paper | papier toilette, papier WC | ورق تواليت, ورق حمام
paper towels, kitchen roll | essuie-tout | ورق مطبخ, مناديل المطبخ
tissues | mouchoirs | مناديل ورقية, محارم
toothpaste | dentifrice | معجون أسنان, معجون الأسنان
toothbrushes, toothbrush | brosses à dents, brosse à dents | فرشاة أسنان
soap | savon, savons | صابون
shampoo | shampoing, shampooing | شامبو
deodorant | déodorant | مزيل عرق, مزيل العرق
laundry detergent, washing powder | lessive | مسحوق غسيل, منظف الغسيل
fabric softener | adoucissant | منعم أقمشة, ملين غسيل
dish soap, washing-up liquid | liquide vaisselle | سائل جلي, سائل غسيل الصحون
dishwasher tablets | tablettes lave-vaisselle, pastilles lave-vaisselle | أقراص غسالة الصحون
bleach | eau de Javel, javel | كلور, ماء جافيل
bin bags, garbage bags, trash bags, rubbish bags | sacs poubelle, sacs poubelles | أكياس قمامة, أكياس القمامة, أكياس زبالة
sponges, sponge | éponges, éponge | إسفنج, إسفنجة
aluminium foil, aluminum foil, tin foil | papier aluminium, papier alu | ورق ألمنيوم
baking paper, parchment paper | papier cuisson, papier sulfurisé | ورق زبدة
batteries, battery | piles, pile | بطاريات, بطارية
light bulbs, light bulb | ampoules, ampoule | مصابيح, لمبات, لمبة
candles, candle | bougies, bougie | شموع, شمعة
"""

_FOLD = str.maketrans({"أ": "ا", "إ": "ا", "آ": "ا", "ى": "ي", "ة": "ه", "œ": "oe", "’": "'", "-": " "})


def _key(text: str) -> str:
    plain = "".join(c for c in unicodedata.normalize("NFKD", text.casefold().translate(_FOLD)) if not unicodedata.combining(c))
    return re.sub(r"\s+", " ", plain).strip(" .,;:!؟?")


def _read() -> tuple[list[dict[str, list[str]]], dict[str, list[tuple[int, str, int]]]]:
    products, index = [], {}
    for n, line in enumerate(LINES.strip().splitlines()):
        names = [[w.strip() for w in part.split(",")] for part in line.split("|")]
        products.append(dict(zip(("en", "fr", "ar"), names, strict=True)))
        for lang, forms in products[-1].items():
            for at, form in enumerate(forms):
                index.setdefault(_key(form), []).append((n, lang, at))
    return products, index


PRODUCTS, INDEX = _read()


def product(text: str, usually: str | None) -> tuple[str, dict[str, str]] | None:
    """(its language, the other two) for a product of the list; None for anything else. "Raisins" is another product in
    English than in French: what the writer mostly writes in decides, and without that the model is asked."""
    found = INDEX.get(_key(text))
    if not found:
        return None
    mine = [f for f in found if f[1] == usually]
    if not mine and len({f[0] for f in found}) > 1:
        return None
    n, lang, at = (mine or found)[0]
    out = {}
    for target, forms in PRODUCTS[n].items():
        if target == lang:
            continue
        # The singular stays one between English and French; Arabic names are collective.
        word = forms[1] if at == 1 and "ar" not in (lang, target) and len(forms) > 1 else forms[0]
        out[target] = word[0].upper() + word[1:]
    return lang, out
