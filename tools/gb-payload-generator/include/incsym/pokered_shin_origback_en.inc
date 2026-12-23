; ROM functions and RAM symbols for Shin Pokemon Red/Blue origback (English, v1.25.0)

DEF CallFunctionInTable = $3D74
DEF SoftReset = $1ED5
DEF SetMapTextPointer = $3EFE
DEF RemovePokemon = $3B21
DEF CableClub_TextBoxBorder = $5A43 ; only draws the cable club border on TRADE_CENTER and COLOSSEUM, which is where the payload runs
DEF Bankswitch = $37C4
DEF LoadCurrentBoxDataBank = $1C
DEF TryLoadSaveFile = $78A3

DEF TradeCenter_PrintPartyListNames = $578A
DEF Serial_ExchangeBytes = $21D4
DEF sMainDataCheckSum = $B523
DEF hLoadedROMBank = $FFB8

DEF wTileMap = $C3A0
DEF wCurrentMenuItem = $CC26
DEF wWhichPokemon = $CF92
DEF wRemoveMonFromBox = $CF95
DEF wUpdateSpritesEnabled = $CFCB
DEF wLinkEnemyTrainerName = $D887
DEF wSerialEnemyDataBlock = $D893
DEF wEnemyPartyCount = $D89C
DEF wEnemyPartySpecies = $D89D
DEF wTrainerHeaderPtr = $DA30
DEF wLinkState = $D12B
DEF wSerialOtherGameboyRandomNumberListBlock = $CD81
