-- Generado por scripts/relevant_teams.py desde relevant_teams.json. No editar a mano.
-- VCT 2027 Kickoffs (Americas / EMEA / Pacific / China): los 48 equipos
begin;

update teams
set relevant = false;

update teams
set relevant = true
where team_id_vlr in (
  -- AMERICAS KICKOFF
  '120',  -- 100T 100 Thieves
  '11058',  -- G2 G2 Esports
  '2355',  -- KRÜ KRÜ Esports
  '2359',  -- LEV LEVIATÁN
  '6961',  -- LOUD LOUD
  '7386',  -- MIBR MIBR
  '1034',  -- NRG NRG
  '2',  -- SEN Sentinels
  '9353',  -- SRB Shopify Rebellion Black
  '15072',  -- 2G 2Game Esports
  '367',  -- 9ZG 9z Globant
  '5038',  -- YFP YFP
  -- EMEA KICKOFF
  '397',  -- BBL BBL Esports
  '2593',  -- FNC FNATIC
  '1184',  -- FUT FUT Esports
  '12694',  -- M8 Gentle Mates
  '8877',  -- KC Karmine Corp
  '1001',  -- TH Team Heretics
  '474',  -- TL Team Liquid
  '2059',  -- VIT Team Vitality
  '14461',  -- BAR Barça eSports
  '7967',  -- MDR Mandatory
  '23069',  -- MMM Mix My Miks
  '4572',  -- GS Galatasaray Esports
  -- PACIFIC KICKOFF
  '277',  -- Crazy Raccoon (no esta en teams)
  '4050',  -- FS FULL SENSE
  '23700',  -- GAM Esports (no esta en teams)
  '17',  -- GEN Gen.G
  '624',  -- PRX Paper Rex
  '878',  -- RRQ Rex Regum Qeon
  '14',  -- T1 T1
  '5448',  -- ZETA ZETA DIVISION
  '11229',  -- VL VARREL
  '18299',  -- QTD QT DIG∞
  '17167',  -- XIP Xipto Esports
  '623',  -- SP Sharper Esports
  -- CHINA KICKOFF
  '1119',  -- AG All Gamers
  '1120',  -- EDG EDward Gaming
  '12010',  -- BLG Bilibili Gaming
  '13576',  -- JDG JD Gaming
  '12685',  -- TE Trace Esports
  '731',  -- TYL TYLOO
  '1224',  -- Weibo Gaming (no esta en teams)
  '13581',  -- XLG Xi Lai Gaming
  '11981',  -- DRG Dragon Ranger Gaming
  '12064',  -- NOVA Nova Esports
  '19531',  -- Any Questions Gaming (no esta en teams)
  '20603'  -- AT A Team
);

commit;

-- control: 44 filas esperadas (48 ids en la lista)
select team_id_vlr, team_id, name from teams where relevant = true order by team_id;
