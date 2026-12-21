; ROM functions and RAM symbols for Shin Pokemon Red JP Version (v1.25.0)

DEF CallFunctionInTable = $3D5F
DEF SoftReset = $1EC0
DEF SetMapTextPointer = $3EE9
DEF RemovePokemon = $3B0C
DEF CableClub_TextBoxBorder = $5A06 ; only draws the cable club border on TRADE_CENTER and COLOSSEUM, which is where the payload runs
DEF Bankswitch = $37AF
DEF LoadCurrentBoxDataBank = $1C
DEF TryLoadSaveFile = $7895

DEF TradeCenter_PrintPartyListNames = $574D
DEF Serial_ExchangeBytes = $21BF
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
