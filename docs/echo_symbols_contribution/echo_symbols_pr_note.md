# Echo VR (PC) network message type names missing from names.tsv

130 names, all from the Echo VR PC client. `hash` is the plain CSymbol64 of the name (lower-cased by the
hash, as in hashes/csymbol64.py). The game sends each message under a *mixed* symbol:
`mix(0x6d451003fb4b172e, csymbol64(name))` (seed from the client's disassembly); the third column below is that
on-the-wire symbol, which reproduces for every name here. `stream-confirmed` rows were seen live in match
recordings (times in the last column); the others are spellings recovered from the client that reproduce a
message symbol the client registers, but were not seen on the wire by us.

| hash (CSymbol64) | name | message symbol (seed-mixed) | seen live |
|---|---|---|---|
| 0xc61603b84e5d4966 | R15ForcePushPlayer | 0x1e7cda39027bb6cc | 29 |
| 0xbdcf169ffdbff175 | R15NetAbilityActivate | 0x06604436ae89aae0 | 342 |
| 0xbfc30d9aefb1f27e | R15NetAbilityCooldown | 0xc4ad1c91b858ef08 | 348 |
| 0xd370c45afe4d2be2 | R15NetActivateExplosion | 0x36ad7f161cfba5a2 |  |
| 0x962ab73f7526d3e0 | R15NetAutoTargetFireBullet | 0x95bcc1e3fec575b2 |  |
| 0x78b345fe1598ce7b | R15NetBalanceSettingsClientReady | 0x10ec6147d112e1e4 |  |
| 0xd004528ed57eb9ab | R15NetBalanceSettingsMassUpdate | 0xe9a4b52cba8b27e7 | 9 |
| 0xc115297741789d0f | R15NetBalanceSettingsUpdate | 0xf81ca8ddf9c39fec |  |
| 0x2fa650849d7441b2 | R15NetBitFieldRequest | 0x06bc9290c472273a |  |
| 0x47328dd123f4bb63 | R15NetBitFieldResponse | 0x13f6ad878f60cb05 | 8 |
| 0x5cea4240ae00b633 | R15NetBotActivateScenario | 0x0fdaad6014282fa7 |  |
| 0x933cefa2f93d6f83 | R15NetBotDisableScenario | 0xdc9c4af990c331b7 |  |
| 0x5d23bd98be7cfd0b | R15NetBotRPC | 0xd29e69cbb5e9f53a |  |
| 0xce5b4eb556ceef84 | R15NetBotSetGear | 0x8d838b6e4df79b4e |  |
| 0x60746880e96c3618 | R15NetCancelGoal | 0x6af7784293e2edab |  |
| 0x880585ce334230ec | R15NetCaptureVolumeReset | 0x3125c641e7b157bd | 4 |
| 0xbda6e0c0a514a193 | R15NetCaptureVolumeSpoofClaim | 0x95206ad1af54d6dd |  |
| 0xf3dfd210da41c235 | R15NetCaptureVolumeUpdate | 0x9fd63bf21c96ef8e | 16902 |
| 0x2000a8ab15c9be15 | R15NetClientPingResponseMsg | 0x67232ca3535df81c |  |
| 0x67e43ae4bd0a66da | R15NetComponentEvent | 0x6e54d0d298bffb17 | 17853 |
| 0x47e85fbd3d188d6d | R15NetCooldownActive | 0x39a7e87c23af7ac6 | 192 |
| 0x47e84cbb2f04956c | R15NetCooldownRefund | 0x795fa17c1eb9ec3a | 182 |
| 0x76965a2856b1077e | R15NetCooldownRefundRequest | 0x440b3c21955733f8 |  |
| 0x4349a706e55a5e2a | R15NetCurrentLoadoutRequest | 0xc66ca34bb55fdc28 | 10 |
| 0xe205fac39c1f425b | R15NetCurrentLoadoutResponse | 0xa52712ec66b2db48 | 100 |
| 0x145e9768e54ebc92 | R15NetDamageableBulletCollision | 0xcf5e411193b929f3 |  |
| 0xaff2ef5d978b0cfc | R15NetDamageableDamageDealt | 0x534e3b3f0f17e56b |  |
| 0x75a444e73448cab9 | R15NetDamageableDealDamage | 0xe669be764c8a1db6 | 343 |
| 0xb5400edb6e771af4 | R15NetDamageableHealthBroadcast | 0x97bbbd245d467354 | 67529 |
| 0xa614e0c876089adf | R15NetDamageableLocallyTrackedDamage | 0x690bb5171245edf2 |  |
| 0x8329c391538c36e2 | R15NetDamageablePlayerKilled | 0xba9db3f79fa8a511 | 213 |
| 0xf8a2de153243f1d0 | R15NetDamageablePlayerRespawn | 0xd2b758303e284785 | 213 |
| 0x58c07fc730fee8bb | R15NetDamageablePlayerRespawnComplete | 0xcad5776e4afc09d2 |  |
| 0x60e90b444d6dcf2a | R15NetDamageableShieldRepaired | 0x87e6b4fa40a91118 | 19 |
| 0xbf6d6579e3b66438 | R15NetExplosionNothingHit | 0x7da3136ff17537ed | 27314 |
| 0x8028123a37c9311b | R15NetExplosionPlayerDamage | 0xc9bf5b1dbb888def | 364 |
| 0xfc5e8db05d3d0561 | R15NetFrisbeeServerGoaliePingWindowReliable | 0xc5f625b6c1903b63 |  |
| 0xce591f40dd0248fb | R15NetGameActivateHealBubbleMsg | 0xc472a1be2ea5776e | 67 |
| 0x114689d3621b1421 | R15NetGameCancelFireGunMsg | 0x9ff4df8105525589 |  |
| 0x22b17b732d183349 | R15NetGameDepositMagazine | 0x56e20c9ef59659ef | 17 |
| 0x39072e623bdda659 | R15NetGameDestroyMagazine | 0x94ff8d9ddf80936d | 185 |
| 0xea776ae74a9e3336 | R15NetGameFireGun | 0xe22470ae4641ee83 | 11258 |
| 0xe6be1acc91a50633 | R15NetGameInputFireGunMsg | 0x58dfab8175b5a7c9 |  |
| 0x896e6ecf844a10c7 | R15NetGameInputPullPinMsg | 0x2adef00270bb598d |  |
| 0x09bd4d370ec8028e | R15NetGameplaySensorTriggered | 0x889bac7502b461f5 |  |
| 0x72ad00f3f41355e8 | R15NetGameplayTeleportPlayer | 0x4d7fcb464e548b84 |  |
| 0xb475cc1220e1faf6 | R15NetGameplayTeleportPlayerRequest | 0x0fbac5d994dde2e8 |  |
| 0x8b7148acffd498ed | R15NetGameReplicateFireGunMsg | 0x36db7e68743f5ffc |  |
| 0xe4a13cafea3b8e19 | R15NetGameReplicatePullPinMsg | 0xfe6f71222eb8826a |  |
| 0x76ac6865e94137af | R15NetGameSetMagazineState | 0x5186cb60ac8ef1a2 | 971 |
| 0xba4e848dc4fc18eb | R15NetGameSpawnMagazine | 0x9cd4195be16305e5 | 202 |
| 0xcac560fd22bfcb75 | R15NetGameSynchronizeCreateMagazine | 0xaa728fdd4683c11b |  |
| 0xc5e7099cc5ba3dff | R15NetHealBubbleParamUpdate | 0x40b2dd75fc72e38f | 637 |
| 0x778b4021f4f0a83a | R15NetIdsRequest | 0xc4fe7b57caab27e2 |  |
| 0x5330ebc1cf3c4413 | R15NetIdsResponse | 0x8f8af081af21cbe7 | 19 |
| 0xcff440e67c5dff9a | R15NetItemEquippedNotification | 0xed0fba849badc7bf |  |
| 0x10f9320fedf5e177 | R15NetLeaderboardMsg | 0x2ae390e83284b8aa |  |
| 0xa239603173fedafc | R15NetLoadoutNumberNotification | 0x80af66bf1e67b474 | 31 |
| 0x186e0dabb7cd6c77 | R15NetNewUnlocks | 0x187008fe3940a327 | 10 |
| 0x84c7c3d95a5c1f99 | R15NetPayloadPosStateUpdateReliable | 0x3ef8a408b935f46b | 270 |
| 0x97fd2566dc21e9bf | R15NetPayloadRequestAutodriveChangeReliable | 0xa9936ede72920da7 |  |
| 0xaedef84875fab47d | R15NetPayloadRequestSpoofedClaimChangeReliable | 0xb5d773ce1f4be6cb |  |
| 0x6f2573b969198611 | R15NetPayloadTrackpointReachedReliable | 0x2b5e8480b5fbd1e3 | 234 |
| 0x7e5743629d79f173 | R15NetPayloadUpdatedAutodriveReliable | 0x66fac59368547aee | 3 |
| 0xc3715f73b50c0281 | R15NetPayloadUpdatedSpoofedClaimersReliable | 0xd172a6bbb6077925 |  |
| 0x4d821869075e0657 | R15NetPayloadUpdateMiscStateReliable | 0x17d4cde80c164a9a | 383 |
| 0x45476ea0019ee20e | R15NetPhysicsSimStateEvent | 0x8f62adba23f15fe0 | 126578 |
| 0x5759d2a8de536b89 | R15NetPlayEmote | 0x7c63c5877b0eee97 | 61 |
| 0xa478dfe8974bb58f | R15NetPlayerEquipmentUpdate | 0x71c59625b07711b9 | 700 |
| 0x9c551e71f51f46f9 | R15NetPlayerPausedMsg | 0xe9426cf2f6cfb73c |  |
| 0x5097718267b9240b | R15NetPlayerStateMsg | 0xc6bb60e8d9e9a3d3 | 117602 |
| 0x4646428075e799b3 | R15NetPooledActorCreate | 0xe82df95823db043b | 16 |
| 0x6bdad65e040a0885 | R15NetPooledActorDestroy | 0xf477a3ea01bf0489 | 16 |
| 0xcf92af9ff65fca90 | R15NetPropertyModifiersAdd | 0xc7227611c153e9de |  |
| 0x259b8709ad8cbe5f | R15NetReliablePostScoreUpdate | 0xb9f8831ab6e068a9 |  |
| 0x64e36d9fd63c20e7 | R15NetReliableStatUpdate | 0x5d84b0c2d4bb6cfc | 7033 |
| 0xcdb95dba7c2bcd79 | R15NetReliableTeamStatUpdate | 0x7ba444f7d419b1a2 | 1586 |
| 0xba51ebfdc32160c9 | R15NetReplicatedClientReady | 0xa026b3042add4e14 |  |
| 0x4aa94bfaee4395a5 | R15NetReplicatedDeltaAck | 0xd0aead470b6648b8 |  |
| 0x09f2c51a3fa53bdd | R15NetReplicatedDeltaUnreliableVars | 0x2ded551babc46dbf | 43092 |
| 0xa10bc3e1b80b7c6a | R15NetRequestUserApplyEntrant | 0xe4c3e33e6d85a049 |  |
| 0x190d5c758d7acba3 | R15NetSaveLoadoutFailure | 0x3eaa5d81cd06fde7 |  |
| 0x191b5c6e9566d8aa | R15NetSaveLoadoutPartial | 0x0d12f3b7fa1d20a0 |  |
| 0x1919586d946acab2 | R15NetSaveLoadoutRequest | 0xa3749626d6d20ef7 |  |
| 0x1918487f826acab5 | R15NetSaveLoadoutSuccess | 0xdb64d31f58e19f74 |  |
| 0xab7df7b60f89e499 | R15NetSensorPing | 0x2050928ad5a3b7d4 | 105 |
| 0xeb420479debdec4f | R15NetServerFrameMsg | 0xc57ec38913be8582 | 43880 |
| 0xb778fdb6168eec91 | R15NetServerInfo | 0xfa563ae00ebff2ba | 10 |
| 0x9c83eed93e0cb5c1 | R15NetSetBits | 0xb043bde1197c11f1 | 4738 |
| 0x6d423e7d76fd822a | R15NetSetOwner | 0x4a2953dc4d5fbaed |  |
| 0xaa1e838c661a5911 | R15NetSocketLink | 0x7b018e4c8a2badcd |  |
| 0x0664e3602eeb2d89 | R15NetSocketUnlink | 0xca7ebf198d10a8a7 |  |
| 0x3d8389b37a1ff921 | R15NetTetherActivate | 0x2ee0c0db2ce55ada |  |
| 0xdb63da15c92819c2 | R15NetTetherConnected | 0x8886462c18d50130 |  |
| 0xbed41ab4baab7c79 | R15NetTetherConnectingUpdate | 0x54a9c1f67ca0a769 |  |
| 0xbfdd0db6b1a16d72 | R15NetTetherConnectionBroken | 0x05fc60a690faebbf |  |
| 0xe261efbeb89f5e90 | R15NetTetherFoundTarget | 0xd6bfbb958e7ba892 |  |
| 0x8b1e9105efe692e3 | R15NetTetherParamUpdate | 0x8608d39bb1844776 |  |
| 0xeb10bca8d58bb0fb | R15NetTierRewardMsg | 0xb3acdcc23a081c92 |  |
| 0x09dfd1664df71583 | R15NetTopAwardsMsg | 0xf28582c141e30960 | 5 |
| 0xf645a8f508012172 | R15NetTouchOwnershipDeclined | 0x8255a3b48e69fd70 |  |
| 0x0725dd594f9eecd8 | R15NetTouchOwnershipGranted | 0x84745d47a4b31f27 |  |
| 0x8631c4a4a640b014 | R15NetTouchOwnershipTransferMailbox | 0x60fd8780fe4017f5 |  |
| 0x79855de4db05de19 | R15NetTouchOwnershipTransferReliable | 0x6f248c06a631d7cb |  |
| 0xd6f21e7b75045ede | R15NetTouchStateEvent | 0x6d9a367ee21a5642 | 13198 |
| 0xd4b5c87d2cfb9279 | R15NetUIDecSettingMsg | 0x1ef9c84f7285f216 |  |
| 0xfb7cb3f656a96981 | R15NetUIIncSettingMsg | 0xe7ece98b6a0ac2b6 |  |
| 0xf2ca277a0e634549 | R15NetUIReplJSONSettings | 0xd69fb5820373ee18 |  |
| 0x1f3f8e2d5807c0e9 | R15NetUIUserChangedSettings | 0x032d1569cbfd89bd |  |
| 0x394938d01d5a0129 | R15NetUnreliableStatUpdate | 0x3fe43afc2a73c712 |  |
| 0x9051b7c8e4869fb0 | R15NetUserAssignTeamRequest | 0xab60f5197bf1f96b |  |
| 0x48b686784e3234c5 | R15NetUserAssignTeamResponse | 0x212d30f7f0093a97 |  |
| 0x9637148157945b19 | R15NetUserPingEstMsg | 0xf85fd7296f268b1b | 257793 |
| 0x9e8773cb1fe95222 | R15NetUserVoipEvent | 0x599b9fd3de2fa94f | 71132 |
| 0x3aaac797203a1088 | R15RemoveStun | 0x0d82d66c7ebdc8f5 |  |
| 0x1ec4ab26afb9a829 | R15RequestDebugInputPlayback | 0xacb4eac11508be1b |  |
| 0x8f96fe5d9339cc3f | R15RequestDebugInputRecording | 0x0bd85a5dd54bacd6 |  |
| 0x7e39b7de1a254737 | R15StartDebugInputPlayback | 0xd22e545ca6894824 |  |
| 0xcfe7585538c065ff | R15StartDebugInputRecording | 0xc04af6bd7f0f523e |  |
| 0x85d35e2eedb7a783 | R15StunMsg | 0x1feb495968559bc3 |  |
| 0x1016418b41c71a69 | R15StunPlayerMsg | 0xccd9ed2d3125ff67 | 23 |
| 0xbd3fd5d1809a3eba | SBroadcasterMailboxBatchEvent | 0xc89ffb4b7ffe08d2 |  |
| 0x416af27a257b0274 | SBroadcasterReliableBatchEvent | 0xfafb84ef95b730c6 |  |
| 0x7ee8c11f624a1c08 | SNSLobbyAddEntrantRequestv4 | 0x97143e7edd127dad |  |
| 0x54befc60880b51f8 | SNSLobbyJoinRequestv4 | 0x6614e8768ff7d5c7 |  |
| 0x68574163dfe55110 | SNSLobbyMatchmakerStatusReceived | 0x6ce7789bc092e891 |  |
| 0x3dfe6105c254c0b9 | SNSLobbySendClientLobbySettings | 0x9b861bf04811a707 |  |
| 0x865568673ec4b43a | SNSLobbySetSpawnBotOnServer | 0x90749770cb818388 |  |
| 0x84c2a1c24b3e1cc2 | SNSLobbyStartSessionv4 | 0x26a3c6d6fd33f791 |  |
| 0x517186c94c5db03a | SNSRefreshProfileForUser | 0x561fe5692b9dde9b |  |
