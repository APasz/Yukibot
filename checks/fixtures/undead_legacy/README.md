# Undead Legacy player data

`ulmPlayer.dat` was generated with `ULM_PlayerDataManager.Write` in the pinned
official UL 2.7.40 DLL (SHA-256
`69446cfa36e04513cb435abce3b6f5561c2bd25e1278317893ffb993e8edf511`),
running in game 2.6's Unity Mono. It contains synthetic accounts only.

Both sections are version 2. Skills and journals contain a current EOS account,
its older `_Renée_旧` character key, and an unrelated Steam account. Skill IDs
exercise multi-byte string lengths. Journal entries include read/unread flags,
an ID containing the EOS identity as plain content, and a UInt64 maximum
timestamp. These payloads must survive migration unchanged.

The file has two consecutive sections: byte version, Int32 record count, then
BinaryWriter UTF-8 account keys and payloads. Each skill payload has an Int32
count and strings. Each journal payload has an Int32 count followed by string,
Boolean, UInt64 entries. The pinned reader also accepts version 1 with this
layout; unknown versions are rejected by Yukibot.
