INCLUDE "include/macros/const.asm"

INCLUDE "include/constants/charmap.asm"
INCLUDE "include/constants/serial_constants.asm"
INCLUDE "include/constants/pokemon_constants.asm"
INCLUDE "include/constants/gen2universal.asm"
INCLUDE "include/constants/gen2specific.asm"
INCLUDE "include/constants/hardware.inc"

SECTION "Payload", ROM0
Payload:
LOAD "RNGSeed", WRAM0[wSerialOtherGameboyRandomNumberListBlock - 1]
RNGSeed:
.end
ds RNGSIZE - (RNGSeed.end - RNGSeed) - 7, 0 ; 7 bytes of preamble that need to be deducted.
ENDL

PartyDataPreamble:
	ds 6, SERIAL_PREAMBLE_BYTE
.end

PartyData:
	ds 6, '<NEXT>' ; This setup is universal, so take JP name size into account.
	ds 5, '<NEXT>' ; on JP, this becomes part of party data. On other versions, this becomes part of the name.
.partyCount
	db '<NEXT>'
.partyList
	ds 7, '<NEXT>'
.tid
	ds 2, '<NEXT>'
.partyData
	db 1 ; mask the next character for the Korean version
	db '<LINE>' ; reset write location to a consistent offset
	ds 171, '<NEXT>'
	ds 32, 'A'
	; The return address is at an odd address that moves with the caller frames, so cover a range.
	; This lands at 0xDFxx on Gold/Silver and at 0xE0xx (echo of the 0xC0xx stack) on Crystal.
	rept 9
	dw SerialPatchListPayload + 0x100 ; Crystal stack smash, odd C0B9..C0C9
	endr
	dw SerialPatchListPayload ; Gold/Silver stack smash at 0xDFCB (so Crystal can't use 0xC0CB)
	rept 17
	dw SerialPatchListPayload + 0x100 ; Crystal stack smash, odd C0CD..C0ED
	endr
	db 1 ; mask the next character for the Korean version
	db '@' ; stop text printing and return to overwritten pointer on non-KOR Gold/Silver/Crystal
	db '<KOR_LINE>'
	ds 69, 	'<KOR_NEXT>'
	db '<KOR_LF>'
	ds 14, 'A'
	dw SerialPatchListKoreanPayload ; stack smash for KOR Gold/Silver
	db '@' ; stop text printing and return to overwritten pointer on KOR Gold/Silver
.end
ds LINKDATASIZE - (PartyData.end - PartyDataPreamble), 0

LOAD "serialPatch", WRAM0[wSerialEnemyMonsPatchList_GS]
SerialPatchPreamble:
	ds 5, SERIAL_PREAMBLE_BYTE
	ds 2, SERIAL_PATCH_LIST_PART_TERMINATOR
.end

SerialPatchListKoreanPayload:
	ds 5, 0
	call ClearScreen ; KOR has some weirdness in how stuff is displayed. This function provides a full reset of the screen.
.end

SerialPatchListPayload: ; on GS: this gets loaded in 0xC5D0. On C: this gets loaded in 0xC6D0. Until we align, we can't rely on jp or call.
	ds 5, 0
	di
	call Bankswitch + 5 ; jump straight to a ret instruction.
.fetchPC
	dec sp
	dec sp
	pop hl ; since interrupts are disabled, we can retrieve the return pointer of the previous call, effectively retrieving a relative address.
	ei
	ld bc, wTileMap - .fetchPC
	push hl ; store relative address for later
	ld l, LOW(.fetchPC) ; we'll use this pointer to modify addresses relative to .fetchPC, but since the payload could be misaligned we need to properly set l.
	add hl, bc ; if GS: hl = 0xC3A0. If C: hl = 0xC4A0.
	ld bc, wSerialPartyMonsPatchList - wTileMap
.clearScreenLoop ; replace all tiles on screen with blank tiles.
	ld a, 0x7F
	ld [hli], a
	dec bc
	ld a, b
	or c
	jr nz, .clearScreenLoop
	ld bc, wMusicFadeID - wSerialPartyMonsPatchList
	add hl, bc ; if GS: hl = 0xC1A9. If C: hl = 0xC2A9.
	ldh [rAUDTERM], a ; a is 0 after the loop. Mutes the note CC leaves playing, the fade is already done on GS/C
	ld [hld], a
	ld [hld], a
	inc a ; prepare a for Bankswitch. Technically not needed on legit carts, but better to not rely on MBC quirks
	ld [hl], 6 ; This disables music from playing
	ld hl, PlaceWaitingText
	rst FarCall ; call 01:4000
	pop hl
	ld bc, .end - .fetchPC ; both .end and .fetchPC share the same misalignment, if any
	add hl, bc ; hl now points to the first byte of SerialPatchListAligned.
	ld de, SerialPatchListAligned ; 0xC800
	ld c, SerialPatchListAligned.end - SerialPatchListAligned ; B is still 0 from ld bc, .end - .fetchPC above
	push de
.alignPayload ; copy remainder of payload to 0xC800, then jump towards it.
	ld a, [hli]
	ld [de], a
	inc de
	dec c
	ret z
	jr .alignPayload ; this entire procedure ensures that the payload gets stored in a consistent location across all versions.
.end
ENDL
LOAD "serialPatchAligned", WRAM0[UNIVERSALALIGNED] ; 0xC800
SerialPatchListAligned:
	ld a, HIGH(SerialPatchListPayload.end)
	sub a, h ; sneaky hack. If we're on GS, this will set the z flag, allowing us to easily determine which version we're running.
	push af
	ld hl, SerialInterrupt + 1 ; retrieve a pointer to Serial.
	ld a, [hli]
	ld h, [hl]
	ld l, a
	ld a, [GLOBAL_CHECKSUM] ; doesn't touch the flags. Used below to spot Crystal Clear
	ld c, SerialOffset_GS ; if we're on GS, there is a 0x66 byte offset between Serial and Serial_ExchangeBytes.
	jr z, .done
	ld c, SerialOffset_C ; if we're on C, the offset is 0x70 bytes instead.
	; no other supported Crystal has 0xA6 as its checksum high byte
	cp HIGH(CRYSTAL_CLEAR_CHECKSUM)
	jr nz, .done
	ld c, SerialOffset_CC ; Crystal Clear moves Serial_ExchangeBytes, so the offset is 0x67 bytes instead.
.done
	add hl, bc
	ld b, a
	ld de, .callPatchedPointer + 1
	ld a, l
	ld [de], a
	inc de
	ld a, h
	ld [de], a
.sendChecksum
	ld hl, PACKET_SEND + 1 ; prepare to send cartridge checksum (0xC6D2)
	ld a, b
	ld [hli], a
	ld a, [GLOBAL_CHECKSUM+1]
	ld [hli], a
	add a, b
	res 7, a
	ld [hl], a	; place checksum
	ld l, LOW(PACKET_RECEIVE)
	ld c, l
	xor a
	ld [hli], a
	ld [hli], a
	ld [hli], a
	ld [hli], a
	ld [hl], c
	inc hl
	ld [hl], h
	ld l, LOW(PACKET_SEND) ; send checksum data from this address
	ld de, SPECIFICPAYLOAD ; receive payload at 0xC900
	ld c, CHECKSUMPACKET_SIZE
	call .callSerial_ExchangeBytes ; send checksum to PTGB, bc = 0000 on exit
	ld e, c ; reset de to 0xC900
	push de
	dec c ; bc = 00FF
	call .callSerial_ExchangeBytes ; receive specific payload from PTGB
	ld e, c ; reset de to 0xC900
	pop hl
	push hl
.findNotPreamble ; we can't be sure if the payload arrived in the exact desired position. Because of this, let's align the payload.
	ld a, [hli]
	cp SERIAL_PREAMBLE_BYTE
	jr z, .findNotPreamble
.alignPayload ; now that we have found the first non-preamble value, let's align it properly.
	ld [de], a
	inc e ; exit if de is back to 0xC900
	ld a, [hli]
	jr nz, .alignPayload
	ld a, [de] ; check first non-preamble byte of payload. If 00, resend checksum (B is 0 by then, so the resent first checksum byte is 00). If FF, reset (PTGB doesn't send it: the pop af below gets the pushed de, not the Gold/Silver flag, so Gold/Silver would read hCGB_C). If any other values, jump to new payload!
	and a, a
	jr z, .sendChecksum
	push de
	inc a
	ld a, IE_JOYPAD | IE_SERIAL | IE_TIMER | IE_VBLANK
	ldh [rIE], a
	ret nz
	pop af ; hCGB has a version-specific address, so retrieve the z flag we used earlier.
	ldh a, [hCGB_GS]
	jr z, .notCrystal
	ldh a, [hCGB_C]
.notCrystal
	add a, BOOTUP_A_CGB - 1
	rst NULL
.callSerial_ExchangeBytes
	ld [hl], SERIAL_PREAMBLE_BYTE
	ASSERT @ == UNIVERSAL_EXCHANGE_BYTES ; the specific payload calls this to skip the preamble write
	ld b, 0
	ld a, IE_SERIAL
	ldh [rIE], a
.callPatchedPointer
	jp .callPatchedPointer
.end
ds PATCHLIST - (SerialPatchListAligned.end - SerialPatchListAligned) - (SerialPatchListPayload.end - SerialPatchListPayload) - (SerialPatchListKoreanPayload.end - SerialPatchListKoreanPayload) - (SerialPatchPreamble.end - SerialPatchPreamble), 0
ENDL