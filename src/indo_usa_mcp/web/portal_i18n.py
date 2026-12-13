"""Hindi / Telugu strings for the portal pages added in the 2026-11-29 redesign: the homepage
sections, the result-row cards, the listing page and the events page. Merged into i18n._T.
Business data (names, addresses, descriptions) is never translated.
"""

T: dict[str, dict[str, str]] = {
    # ---- category names
    "vl_restaurants": {"en": "Restaurants", "hi": "रेस्टोरेंट", "te": "రెస్టారెంట్లు"},
    "vl_groceries": {"en": "Groceries", "hi": "ग्रोसरी", "te": "గ్రోసరీ"},
    "vl_sweets": {"en": "Sweets & Bakeries", "hi": "मिठाई और बेकरी", "te": "స్వీట్లు & బేకరీలు"},
    "vl_temples": {"en": "Temples", "hi": "मंदिर", "te": "ఆలయాలు"},
    "vl_studios": {"en": "Yoga & Dance Studios", "hi": "योग और नृत्य स्टूडियो", "te": "యోగా & నృత్య స్టూడియోలు"},
    "vl_salons": {"en": "Salons", "hi": "सैलून", "te": "సెలూన్లు"},
    "vl_apparel": {"en": "Apparel & Jewelry", "hi": "कपड़े और गहने", "te": "దుస్తులు & ఆభరణాలు"},
    "vl_events": {"en": "Events", "hi": "कार्यक्रम", "te": "కార్యక్రమాలు"},
    "vl_professionals": {"en": "Professionals", "hi": "डॉक्टर और पेशेवर", "te": "డాక్టర్లు & నిపుణులు"},
    "vl_services": {"en": "Community Services", "hi": "सामुदायिक सेवाएँ", "te": "సమాజ సేవలు"},
    "vl_community": {"en": "Community & Associations", "hi": "समुदाय और संगठन", "te": "సమాజం & సంఘాలు"},
    "vl_legal": {"en": "Immigration & Legal", "hi": "इमिग्रेशन और कानूनी", "te": "ఇమ్మిగ్రేషన్ & న్యాయ"},
    "vl_education": {"en": "Education & Tutoring", "hi": "शिक्षा और ट्यूशन", "te": "విద్య & ట్యూషన్"},
    "vl_realestate": {"en": "Real Estate", "hi": "रियल एस्टेट", "te": "రియల్ ఎస్టేట్"},
    "vl_finance": {"en": "Finance & Tax", "hi": "वित्त और टैक्स", "te": "ఫైనాన్స్ & ట్యాక్స్"},

    # ---- homepage
    "h_hero_near": {"en": "Find trusted Indian businesses, temples & events near you",
                    "hi": "अपने पास भरोसेमंद भारतीय व्यवसाय, मंदिर और कार्यक्रम खोजें",
                    "te": "మీ దగ్గర నమ్మకమైన భారతీయ వ్యాపారాలు, ఆలయాలు & కార్యక్రమాలు కనుగొనండి"},
    "h_hero_in": {"en": "Find trusted Indian businesses, temples & events in {city}",
                  "hi": "{city} में भरोसेमंद भारतीय व्यवसाय, मंदिर और कार्यक्रम खोजें",
                  "te": "{city}లో నమ్మకమైన భారతీయ వ్యాపారాలు, ఆలయాలు & కార్యక్రమాలు కనుగొనండి"},
    "h_hero_sub": {"en": "Restaurants, groceries, temples, doctors, salons, classes, events and deals for the Indian community "
                         "across the USA — reviewed by the community, verified by owners.",
                   "hi": "पूरे अमेरिका में भारतीय समुदाय के लिए रेस्टोरेंट, ग्रोसरी, मंदिर, डॉक्टर, सैलून, क्लास, कार्यक्रम और डील्स — "
                         "समुदाय की समीक्षाओं और मालिकों की पुष्टि के साथ।",
                   "te": "అమెరికా అంతటా భారతీయ సమాజం కోసం రెస్టారెంట్లు, గ్రోసరీ, ఆలయాలు, డాక్టర్లు, సెలూన్లు, క్లాసులు, కార్యక్రమాలు, "
                         "డీల్స్ — సమాజం సమీక్షించినవి, యజమానులు ధృవీకరించినవి."},
    "h_showing": {"en": "Showing", "hi": "दिखा रहे हैं", "te": "చూపిస్తున్నది"},
    "h_type_city": {"en": "Type a city in the search box, or use {near}.",
                    "hi": "सर्च बॉक्स में शहर लिखें, या {near} इस्तेमाल करें।",
                    "te": "సెర్చ్ బాక్స్‌లో నగరం టైప్ చేయండి, లేదా {near} వాడండి."},
    "d_offer": {"en": "Offer", "hi": "ऑफ़र", "te": "ఆఫర్"},
    "d_claim_db": {"en": "Claim on DealsBanana", "hi": "DealsBanana पर पाएँ", "te": "DealsBananaలో పొందండి"},
    "e_ask": {"en": "Ask {name} what's on near you →", "hi": "{name} से पूछें, आपके पास क्या हो रहा है →",
              "te": "మీ దగ్గర ఏముందో {name}ను అడగండి →"},
    "h_popular": {"en": "Popular:", "hi": "लोकप्रिय:", "te": "ప్రముఖమైనవి:"},
    "t_listings": {"en": "{n}+ listings", "hi": "{n}+ लिस्टिंग", "te": "{n}+ లిస్టింగ్‌లు"},
    "t_listings_sub": {"en": "Indian businesses & temples", "hi": "भारतीय व्यवसाय और मंदिर", "te": "భారతీయ వ్యాపారాలు & ఆలయాలు"},
    "t_verified": {"en": "Verified owners", "hi": "सत्यापित मालिक", "te": "ధృవీకరించిన యజమానులు"},
    "t_verified_sub": {"en": "look for the badge", "hi": "बैज देखें", "te": "బ్యాడ్జ్ చూడండి"},
    "t_reviews": {"en": "Real reviews", "hi": "असली समीक्षाएँ", "te": "నిజమైన సమీక్షలు"},
    "t_reviews_sub": {"en": "from the community", "hi": "समुदाय से", "te": "సమాజం నుంచి"},
    "t_langs": {"en": "3 languages", "hi": "3 भाषाएँ", "te": "3 భాషలు"},
    "h_browse_cat": {"en": "Browse by category", "hi": "श्रेणी के अनुसार देखें", "te": "వర్గం వారీగా చూడండి"},
    "h_top_in": {"en": "Top-rated in {where}", "hi": "{where} में सबसे बेहतर रेटिंग", "te": "{where}లో అత్యుత్తమ రేటింగ్"},
    "h_top_usa": {"en": "Top-rated across the USA", "hi": "पूरे अमेरिका में सबसे बेहतर रेटिंग", "te": "అమెరికా అంతటా అత్యుత్తమ రేటింగ్"},
    "h_browse_all": {"en": "Browse all", "hi": "सब देखें", "te": "అన్నీ చూడండి"},
    "h_deals": {"en": "Deals & offers", "hi": "डील्स और ऑफ़र", "te": "డీల్స్ & ఆఫర్లు"},
    "h_all_deals": {"en": "All deals", "hi": "सभी डील्स", "te": "అన్ని డీల్స్"},
    "h_events_week": {"en": "Events this week", "hi": "इस हफ़्ते के कार्यक्रम", "te": "ఈ వారం కార్యక్రమాలు"},
    "h_all_events": {"en": "All events", "hi": "सभी कार्यक्रम", "te": "అన్ని కార్యక్రమాలు"},
    "h_posters": {"en": "New community posters", "hi": "समुदाय के नए पोस्टर", "te": "సమాజం కొత్త పోస్టర్లు"},
    "h_posters_sub": {"en": "Events, classes, promotions and notices people posted this week",
                      "hi": "इस हफ़्ते लोगों के लगाए कार्यक्रम, क्लास, ऑफ़र और सूचनाएँ",
                      "te": "ఈ వారం ప్రజలు పెట్టిన కార్యక్రమాలు, క్లాసులు, ఆఫర్లు, ప్రకటనలు"},
    "h_board": {"en": "Community board", "hi": "सामुदायिक बोर्ड", "te": "సమాజ బోర్డు"},
    "h_ask_title": {"en": "Not sure where to start? Ask {name}", "hi": "कहाँ से शुरू करें? {name} से पूछें",
                    "te": "ఎక్కడ మొదలుపెట్టాలో తెలియదా? {name}ను అడగండి"},
    "h_ask_sub": {"en": "Our assistant answers in English, हिंदी or తెలుగు — by text or voice — from verified listings, events "
                        "and community knowledge.",
                  "hi": "हमारा सहायक English, हिंदी या తెలుగు में जवाब देता है — लिखकर या बोलकर — सत्यापित लिस्टिंग, कार्यक्रमों "
                        "और समुदाय की जानकारी से।",
                  "te": "మా సహాయకుడు English, हिंदी లేదా తెలుగులో జవాబిస్తుంది — టైప్ చేసి లేదా మాట్లాడి — ధృవీకరించిన లిస్టింగ్‌లు, "
                        "కార్యక్రమాలు, సమాజ సమాచారం నుంచి."},
    "h_ask_btn": {"en": "Ask {name}", "hi": "{name} से पूछें", "te": "{name}ను అడగండి"},
    "h_news": {"en": "News for Indians in the USA", "hi": "अमेरिका में भारतीयों के लिए समाचार",
               "te": "అమెరికాలోని భారతీయుల కోసం వార్తలు"},
    "h_all_news": {"en": "All news", "hi": "सभी समाचार", "te": "అన్ని వార్తలు"},
    "ob_title": {"en": "Own an Indian business? Get found.", "hi": "भारतीय व्यवसाय है? लोगों तक पहुँचें।",
                 "te": "భారతీయ వ్యాపారం ఉందా? అందరికీ కనిపించండి."},
    "ob_sub": {"en": "Claim or add your listing in two minutes. Appear in search, on the map, in Dost's answers and in AI "
                     "assistants — with your photos, hours, deals and reviews.",
               "hi": "दो मिनट में अपनी लिस्टिंग क्लेम करें या जोड़ें। सर्च, मैप, दोस्त के जवाबों और AI सहायकों में दिखें — "
                     "अपनी फ़ोटो, समय, डील्स और समीक्षाओं के साथ।",
               "te": "రెండు నిమిషాల్లో మీ లిస్టింగ్‌ను క్లెయిమ్ చేయండి లేదా చేర్చండి. సెర్చ్, మ్యాప్, దోస్త్ జవాబులు, AI సహాయకుల్లో "
                     "కనిపించండి — మీ ఫోటోలు, సమయాలు, డీల్స్, సమీక్షలతో."},
    "ob_how": {"en": "How it works", "hi": "यह कैसे काम करता है", "te": "ఇది ఎలా పనిచేస్తుంది"},
    "ob_free": {"en": "Free", "hi": "मुफ़्त", "te": "ఉచితం"},

    # ---- result rows
    "c_call": {"en": "Call", "hi": "कॉल करें", "te": "కాల్ చేయండి"},
    "c_view": {"en": "View details", "hi": "विवरण देखें", "te": "వివరాలు చూడండి"},
    "c_open": {"en": "Open now", "hi": "अभी खुला", "te": "ఇప్పుడు తెరిచి ఉంది"},
    "c_closed": {"en": "Closed now", "hi": "अभी बंद", "te": "ఇప్పుడు మూసి ఉంది"},
    "c_directions": {"en": "Directions", "hi": "रास्ता", "te": "దారి"},
    "c_website": {"en": "Website", "hi": "वेबसाइट", "te": "వెబ్‌సైట్"},
    "c_verified": {"en": "Verified", "hi": "सत्यापित", "te": "ధృవీకరించబడింది"},
    "c_deal": {"en": "Deal", "hi": "डील", "te": "డీల్"},
    "c_complete": {"en": "Complete profile", "hi": "पूरी प्रोफ़ाइल", "te": "పూర్తి ప్రొఫైల్"},

    # ---- listing page
    "l_about": {"en": "About", "hi": "परिचय", "te": "గురించి"},
    "l_hours": {"en": "Hours", "hi": "समय", "te": "సమయాలు"},
    "l_menu": {"en": "Menu & services", "hi": "मेन्यू और सेवाएँ", "te": "మెనూ & సేవలు"},
    "l_full_menu": {"en": "Full menu →", "hi": "पूरा मेन्यू →", "te": "పూర్తి మెనూ →"},
    "l_follow": {"en": "Follow:", "hi": "फ़ॉलो करें:", "te": "ఫాలో చేయండి:"},
    "l_closed_day": {"en": "Closed", "hi": "बंद", "te": "మూసి"},
    "l_no_ratings": {"en": "No ratings yet", "hi": "अभी कोई रेटिंग नहीं", "te": "ఇంకా రేటింగ్‌లు లేవు"},
    "l_call": {"en": "Call {phone}", "hi": "कॉल करें {phone}", "te": "కాల్ చేయండి {phone}"},
    "l_message": {"en": "Message the business", "hi": "व्यवसाय को संदेश भेजें", "te": "వ్యాపారానికి సందేశం పంపండి"},
    "l_msg_short": {"en": "Message", "hi": "संदेश", "te": "సందేశం"},
    "l_claim_q": {"en": "Is this your business?", "hi": "क्या यह आपका व्यवसाय है?", "te": "ఇది మీ వ్యాపారమేనా?"},
    "l_claim_sub": {"en": "Claim it free to update hours, photos and menu, reply to reviews and get customer messages.",
                    "hi": "मुफ़्त में क्लेम करें — समय, फ़ोटो और मेन्यू बदलें, समीक्षाओं का जवाब दें और ग्राहकों के संदेश पाएँ।",
                    "te": "ఉచితంగా క్లెయిమ్ చేయండి — సమయాలు, ఫోటోలు, మెనూ మార్చండి, సమీక్షలకు జవాబివ్వండి, కస్టమర్ సందేశాలు పొందండి."},
    "l_claim_btn": {"en": "Claim this listing", "hi": "यह लिस्टिंग क्लेम करें", "te": "ఈ లిస్టింగ్‌ను క్లెయిమ్ చేయండి"},
    "l_similar": {"en": "Similar {what} near {where}", "hi": "{where} के पास मिलते-जुलते {what}",
                  "te": "{where} దగ్గర ఇలాంటి {what}"},

    # ---- events page
    "e_title": {"en": "Upcoming Indian events in {where}", "hi": "{where} में आने वाले भारतीय कार्यक्रम",
                "te": "{where}లో రాబోయే భారతీయ కార్యక్రమాలు"},
    "e_the_usa": {"en": "the USA", "hi": "अमेरिका", "te": "అమెరికా"},
    "e_sub": {"en": "Festivals, pujas, garba, concerts, classes and community gatherings.",
              "hi": "त्योहार, पूजा, गरबा, कॉन्सर्ट, क्लास और सामुदायिक मिलन।",
              "te": "పండుగలు, పూజలు, గర్బా, కచేరీలు, క్లాసులు, సమాజ కలయికలు."},
    "e_post": {"en": "Post your event poster — free", "hi": "अपने कार्यक्रम का पोस्टर लगाएँ — मुफ़्त",
               "te": "మీ కార్యక్రమం పోస్టర్ పెట్టండి — ఉచితం"},
    "e_all": {"en": "All", "hi": "सभी", "te": "అన్నీ"},
    "e_weekend": {"en": "This weekend", "hi": "इस वीकेंड", "te": "ఈ వీకెండ్"},
    "e_puja": {"en": "Puja & religious", "hi": "पूजा और धार्मिक", "te": "పూజ & ఆధ్యాత్మికం"},
    "e_garba": {"en": "Garba & dandiya", "hi": "गरबा और डांडिया", "te": "గర్బా & దాండియా"},
    "e_festivals": {"en": "Festivals", "hi": "त्योहार", "te": "పండుగలు"},
    "e_concerts": {"en": "Concerts", "hi": "कॉन्सर्ट", "te": "కచేరీలు"},
    "e_workshops": {"en": "Workshops & classes", "hi": "वर्कशॉप और क्लास", "te": "వర్క్‌షాప్‌లు & క్లాసులు"},
    "e_dance": {"en": "Dance", "hi": "नृत्य", "te": "నృత్యం"},
    "e_upcoming": {"en": "{n} upcoming", "hi": "{n} आने वाले", "te": "{n} రాబోయేవి"},
    "e_none": {"en": "No events match yet.", "hi": "अभी कोई कार्यक्रम नहीं मिला।", "te": "ఇంకా కార్యక్రమాలు లేవు."},
    "e_none_sub": {"en": "Try another filter, or post a poster for an event you know about — it's up in a minute.",
                   "hi": "दूसरा फ़िल्टर आज़माएँ, या किसी कार्यक्रम का पोस्टर लगाएँ — एक मिनट में लग जाएगा।",
                   "te": "మరో ఫిల్టర్ ప్రయత్నించండి, లేదా మీకు తెలిసిన కార్యక్రమం పోస్టర్ పెట్టండి — నిమిషంలో వస్తుంది."},
    "e_by_city": {"en": "Events by city", "hi": "शहर के अनुसार कार्यक्रम", "te": "నగరం వారీగా కార్యక్రమాలు"},
    "e_poster": {"en": "Poster", "hi": "पोस्टर", "te": "పోస్టర్"},
}

# ---- dates (full day names, full + short month names) for event headings and date badges
_DAYS = [("Monday", "सोमवार", "సోమవారం"), ("Tuesday", "मंगलवार", "మంగళవారం"), ("Wednesday", "बुधवार", "బుధవారం"),
         ("Thursday", "गुरुवार", "గురువారం"), ("Friday", "शुक्रवार", "శుక్రవారం"), ("Saturday", "शनिवार", "శనివారం"),
         ("Sunday", "रविवार", "ఆదివారం")]
_MONTHS = [("January", "जनवरी", "జనవరి", "जन", "జన"), ("February", "फ़रवरी", "ఫిబ్రవరి", "फ़र", "ఫిబ్ర"),
           ("March", "मार्च", "మార్చి", "मार्च", "మార్చి"), ("April", "अप्रैल", "ఏప్రిల్", "अप्रै", "ఏప్రి"),
           ("May", "मई", "మే", "मई", "మే"), ("June", "जून", "జూన్", "जून", "జూన్"),
           ("July", "जुलाई", "జులై", "जुला", "జులై"), ("August", "अगस्त", "ఆగస్టు", "अग", "ఆగ"),
           ("September", "सितंबर", "సెప్టెంబర్", "सित", "సెప్టెం"), ("October", "अक्टूबर", "అక్టోబర్", "अक्टू", "అక్టో"),
           ("November", "नवंबर", "నవంబర్", "नव", "నవం"), ("December", "दिसंबर", "డిసెంబర్", "दिस", "డిసెం")]
for _i, (_en, _hi, _te) in enumerate(_DAYS):
    T[f"dayf_{_i}"] = {"en": _en, "hi": _hi, "te": _te}
for _i, (_en, _hi, _te, _hs, _ts) in enumerate(_MONTHS, start=1):
    T[f"mon_{_i}"] = {"en": _en, "hi": _hi, "te": _te}
    T[f"mons_{_i}"] = {"en": _en[:3], "hi": _hs, "te": _ts}
