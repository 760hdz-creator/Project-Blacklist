# Phase 1 audit summary (2026-11-27)

BLUS31025 v01.00. EBOOT.BIN decrypted with RPCS3 v0.0.43-20663 (`--decrypt`) to EBOOT.elf (ELF64 BE, EM_PPC64, ET_EXEC).

## SPU images (20 embedded)
| image | what |
|---|---|
| 0000, 0001 | SPURS job: particle emitter update / post-tick transform (game code, JOBCRT v14) |
| 0002 | SPURS job: soft body (cloth) update (game code) |
| 0003 | SPURS job: Sony Edge zlib inflate 1.2.3.0 (SDK middleware) |
| 0005, 0006 | SPURS jobs, unnamed (game code) |
| 0004, 0008-0011 | SPURS taskset/policy images built on libspurs/libsync (SDK 3.40-4.30) |
| 0007, 0012 | MultiStream audio: MSMP3 decoder task + SPURS MP3 mixer (Sony middleware) |
| 0013-0019 | small SDK 4.20 images, unnamed (likely RAD/Bink task and utility) |

## Middleware found in EBOOT strings
Bink video (90 .bik files, "RAD Game Tools Task"), Sony MultiStream audio (MP3 on SPU), Havok physics,
Scaleform UI, Unreal-derived (LEAD) engine, Uplay checks (`m_bStartScreenUplayChecksCompleted`, UplayBrowser.ppu.self).
No cellVdec, cellAdec, cellAtrac or cellResc imports: video and audio decode run inside the game, so FFmpeg is not needed.

## Full import and loader tables
Imports: 380 stubs, 380 unique NIDs, 26 modules, 336 named by the NID database.

## Loader

| field | value |
|---|---|
| entry_opd | 0x1f647e8 |
| entry_code | 0x2c220 |
| entry_toc | 0x1ff7700 |
| module_toc | 0x1ff7700 |
| opd_base | 0x1f62fa8 |
| opd_size | 0x8c758 |
| opd_count | 71915 |
| function_count | 54446 |
| load_segments | 2 |

## PT_LOAD segments

| vaddr | filesz | memsz | flags | offset |
|---|---|---|---|---|
| 0x10000 | 0x1f4b208 | 0x1f4b208 | 4194309 | 0x0 |
| 0x1f60000 | 0xc9380 | 0x4fa818 | 6291462 | 0x1f50000 |

## Core engine modules

| module | imports | named | functions |
|---|---|---|---|
| cellAudio | 12 | 12 | cellAudioInit, cellAudioUnsetPersonalDevice, cellAudioSetNotifyEventQueue, cellAudioPortClose, cellAudioSetPersonalDevice, cellAudioSetPortLevel, cellAudioPortStop, cellAudioGetPortConfig, cellAudioPortStart, cellAudioQuit, cellAudioPortOpen, cellAudioRemoveNotifyEventQueue |
| cellFiber | 8 | 1 | 0x1036193, 0x31252ec3, 0x34a81091, _cellFiberPpuInitialize, 0x72086315, 0xaba1c563, 0xb3a48079, 0xd0066b17 |
| cellGame | 6 | 6 | cellGameGetParamString, cellGameCreateGameData, cellGameContentPermit, cellGameSetParamString, cellGameDataCheck, cellGameBootCheck |
| cellGcmSys | 26 | 26 | cellGcmGetTiledPitchSize, cellGcmSetUserHandler, _cellGcmInitBody, _cellGcmSetFlipCommand, cellGcmAddressToOffset, cellGcmGetTimeStampLocation, _cellGcmFunc15, cellGcmBindTile, cellGcmSetFlipMode, cellGcmGetDefaultCommandWordSize, cellGcmMapEaIoAddress, cellGcmGetDefaultSegmentWordSize, cellGcmSetDefaultFifoSize, cellGcmBindZcull, cellGcmSetFlipHandler, cellGcmSetDisplayBuffer, cellGcmGetControlRegister, cellGcmGetReportDataLocation, cellGcmUnbindZcull, cellGcmSetVBlankHandler, cellGcmResetFlipStatus, cellGcmSetTileInfo, _cellGcmSetFlipCommandWithWaitLabel, cellGcmUnbindTile, cellGcmGetConfiguration, cellGcmGetLabelAddress |
| cellRtc | 6 | 6 | cellRtcGetCurrentClockLocalTime, cellRtcConvertLocalTimeToUtc, cellRtcSetTick, cellRtcGetDayOfWeek, cellRtcConvertUtcToLocalTime, cellRtcGetTick |
| cellSpurs | 44 | 44 | cellSpursAttributeSetNamePrefix, _cellSpursTasksetAttributeInitialize, cellSpursCreateTaskWithAttribute, cellSpursDestroyTaskset2, cellSpursEventFlagDetachLv2EventQueue, cellSpursCreateJobChainWithAttribute, cellSpursInitializeWithAttribute2, _cellSpursJobChainAttributeInitialize, cellSpursEventFlagWait, cellSpursCreateTaskset2, cellSpursDetachLv2EventQueue, cellSpursCreateTaskset, cellSpursTraceInitialize, _cellSpursEventFlagInitialize, cellSpursTasksetAttributeSetName, cellSpursJobGuardInitialize, cellSpursShutdownJobChain, cellSpursTraceFinalize, cellSpursTryJoinTask2, cellSpursSetMaxContention, cellSpursGetJobChainId, cellSpursEventFlagAttachLv2EventQueue, _cellSpursAttributeInitialize, cellSpursAttributeEnableSystemWorkload, cellSpursJoinTaskset, cellSpursJobChainAttributeSetName, cellSpursShutdownTaskset, cellSpursJoinTask2, cellSpursJoinJobChain, cellSpursAttributeSetSpuThreadGroupType, cellSpursInitializeWithAttribute, _cellSpursTaskAttributeInitialize, cellSpursAttachLv2EventQueue, cellSpursCreateTask, cellSpursCreateTasksetWithAttribute, _cellSpursTasksetAttribute2Initialize, cellSpursFinalize, cellSpursTraceStart, cellSpursJobGuardNotify, cellSpursTraceStop, _cellSpursSendSignal, cellSpursCreateTask2, cellSpursRunJobChain, cellSpursEventFlagSet |
| cellSpursJq | 14 | 11 | cellSpursJobQueueAttributeSetMaxSizeJobDescriptor, cellSpursJobQueueAttributeInitialize, cellSpursJobQueueAttributeSetMaxGrab, cellSpursShutdownJobQueue, cellSpursJoinJobQueue, 0x983be7fc, 0xb53436e7, 0xc39173a4, cellSpursJobQueuePort2Destroy, _cellSpursJobQueuePort2PushJobBody, cellSpursJobQueuePort2Create, cellSpursJobQueuePort2Sync, cellSpursJobQueuePort2PushSync, cellSpursJobQueueAttributeSetIsHaltOnError |
| cellSync | 12 | 10 | cellSyncLFQueueSize, cellSyncMutexLock, cellSyncLFQueueClear, cellSyncMutexUnlock, cellSyncMutexInitialize, cellSyncLFQueueInitialize, 0xba5961ca, cellSyncRwmRead, cellSyncMutexTryLock, 0xe1bc7add, cellSyncRwmWrite, cellSyncRwmInitialize |
| cellSysmodule | 3 | 3 | cellSysmoduleUnloadModule, cellSysmoduleLoadModule, cellSysmoduleIsLoaded |
| cellSysutil | 28 | 28 | cellSysutilUnregisterCallback, cellVideoOutConfigure, cellSysutilCheckCallback, cellVideoOutGetDeviceInfo, cellMsgDialogClose, cellOskDialogUnloadAsync, cellSysutilGetSystemParamInt, cellAudioOutConfigure, cellMsgDialogAbort, cellMsgDialogOpen2, cellAudioOutGetDeviceInfo, cellOskDialogLoadAsync, cellVideoOutGetState, cellSaveDataAutoSave2, cellSysutilGetSystemParamString, cellMsgDialogProgressBarInc, cellMsgDialogProgressBarSetMsg, cellSysutilRegisterCallback, cellOskDialogSetKeyLayoutOption, cellOskDialogAbort, cellAudioOutGetSoundAvailability, cellAudioOutSetCopyControl, cellVideoOutGetResolution, cellAudioOutGetNumberOfDevice, cellAudioOutGetConfiguration, cellOskDialogSetLayoutMode, cellAudioOutGetState, cellSaveDataAutoLoad2 |
| sysPrxForUser | 28 | 28 | sys_lwmutex_lock, sys_lwmutex_unlock, sys_lwcond_destroy, sys_ppu_thread_create, sys_lwcond_wait, _sys_process_atexitspawn, sys_lwmutex_create, sys_ppu_thread_get_id, sys_prx_register_library, _sys_spu_printf_initialize, sys_spinlock_unlock, sys_game_process_exitspawn2, sys_spinlock_trylock, sys_initialize_tls, sys_time_get_system_time, sys_spinlock_initialize, _sys_process_at_Exitspawn, sys_spinlock_lock, sys_prx_exitspawn_with_level, sys_ppu_thread_once, sys_lwmutex_trylock, sys_ppu_thread_exit, sys_lwmutex_destroy, sys_lwcond_create, _sys_spu_printf_finalize, sys_spu_image_close, sys_process_exit, sys_lwcond_signal_all |
| sys_fs | 25 | 24 | cellFsFtruncate, cellFsRmdir, cellFsClose, cellFsOpendir, cellFsRead, cellFsReaddir, cellFsOpen, cellFsStat, cellFsAioCancel, cellFsUnlink, cellFsFsync, cellFsChmod, cellFsGetDirectoryEntries, cellFsAioFinish, cellFsLseek, cellFsSdataOpen, cellFsMkdir, cellFsUtime, cellFsAioRead, 0xd73938df, cellFsAioInit, cellFsWrite, cellFsFstat, cellFsRename, cellFsClosedir |
| sys_io | 6 | 6 | cellPadInit, cellPadEnd, cellPadSetPortSetting, cellPadGetData, cellPadGetInfo2, cellPadSetActDirect |

## Online / PSN modules (offline stubs)

| module | imports | named | functions |
|---|---|---|---|
| cellHttp | 24 | 14 | cellHttpCreateTransaction, cellHttpResponseGetStatusCode, 0x1395d8d1, 0x211d8ba3, 0x224e1610, cellHttpInit, 0x2d52848b, cellHttpDestroyTransaction, cellHttpResponseGetContentLength, cellHttpCreateClient, cellHttpsInit, cellHttpRecvResponse, 0x71714cdc, 0x8eaf47a3, cellHttpInitCookie, cellHttpDestroyClient, cellHttpSendRequest, 0xaf73a64e, cellHttpResponseGetAllHeaders, cellHttpEnd, 0xd7471088, 0xd7d3cd5d, cellHttpsEnd, 0xed993147 |
| cellHttpUtil | 4 | 1 | 0x4accebf, cellHttpUtilParseUri, 0xa3457869, 0xe1fb0ebd |
| cellNetCtl | 7 | 7 | cellNetCtlNetStartDialogLoadAsync, cellNetCtlNetStartDialogUnloadAsync, cellNetCtlTerm, cellNetCtlGetInfo, cellNetCtlNetStartDialogAbortAsync, cellNetCtlGetState, cellNetCtlInit |
| cellSsl | 3 | 3 | cellSslEnd, cellSslCertificateLoader, cellSslInit |
| cellSysutilAvconfExt | 8 | 0 | 0xbddef7d, 0x65bf9ea3, 0xc3273d9b, 0xc7087631, 0xe4645af8, 0xeb6c50fb, 0xeb6fcff1, 0xfa6bcc17 |
| sceNp | 42 | 41 | sceNpBasicSendMessageGui, sceNpManagerGetTicket, sceNpSignalingGetConnectionInfo, sceNpManagerGetAccountAge, 0x32c78a6a, sceNpBasicRegisterContextSensitiveHandler, sceNpTerm, sceNpManagerUnregisterCallback, sceNpManagerGetTicketParam, sceNpBasicSetPresenceDetails2, sceNpLookupInit, sceNpSignalingActivateConnection, sceNpSignalingCreateCtx, sceNpBasicGetFriendPresenceByIndex2, sceNpBasicRecvMessageAttachmentLoad, sceNpManagerGetContentRatingFlag, sceNpBasicGetBlockListEntryCount, sceNpBasicRecvMessageCustom, sceNpManagerRequestTicket2, sceNpLookupTerm, sceNpManagerGetEntitlementById, sceNpManagerGetStatus, sceNpSignalingDestroyCtx, sceNpBasicUnregisterHandler, sceNpDrmIsAvailable, sceNpBasicGetFriendListEntryCount, sceNpManagerGetAccountRegion, sceNpManagerGetEntitlementIdList, sceNpBasicRegisterHandler, sceNpInit, sceNpManagerGetOnlineId, sceNpSignalingGetConnectionStatus, sceNpLookupCreateTitleCtx, sceNpProfileCallGui, sceNpUtilCmpNpId, sceNpBasicGetEvent, sceNpDrmProcessExitSpawn2, sceNpManagerRegisterCallback, sceNpManagerGetChatRestrictionFlag, sceNpBasicGetBlockListEntry, sceNpSignalingDeactivateConnection, sceNpManagerGetNpId |
| sceNp2 | 14 | 14 | sceNpMatching2GetWorldInfoList, sceNpMatching2LeaveRoom, sceNpMatching2Term2, sceNpMatching2GetServerInfo, sceNpMatching2GetEventData, sceNp2Init, sceNpMatching2JoinRoom, sceNpMatching2ContextStartAsync, sceNpMatching2RegisterContextCallback, sceNpMatching2GetServerIdListLocal, sceNpMatching2CreateContext, sceNpMatching2SetDefaultRequestOptParam, sceNpMatching2CreateJoinRoom, sceNpMatching2Init2 |
| sceNpCommerce2 | 5 | 5 | sceNpCommerce2Init, sceNpCommerce2Term, sceNpCommerce2DestroyCtx, sceNpCommerce2CreateCtx, sceNpCommerce2ExecuteStoreBrowse |
| sceNpTrophy | 13 | 13 | sceNpTrophyRegisterContext, sceNpTrophyCreateHandle, sceNpTrophyGetRequiredDiskSpace, sceNpTrophyDestroyContext, sceNpTrophyInit, sceNpTrophyAbortHandle, sceNpTrophyGetGameInfo, sceNpTrophyDestroyHandle, sceNpTrophyUnlockTrophy, sceNpTrophyTerm, sceNpTrophyGetTrophyUnlockState, sceNpTrophyCreateContext, sceNpTrophyGetTrophyInfo |
| sys_net | 28 | 23 | 0x51ee3ee, sys_net_initialize_network_ex, getsockname, recvfrom, listen, 0x3f09e20a, getsockopt, _sys_net_errno_loc, connect, socketclose, gethostbyname, inet_ntoa, setsockopt, 0x8af3825e, sendto, socket, shutdown, bind, sys_net_show_ifconfig, sys_net_finalize_network, _sys_net_h_errno_loc, accept, 0xc98a3146, inet_addr, send, 0xf7ac8941, recv, sys_net_free_thread_context |

## Other modules

| module | imports | named | functions |
|---|---|---|---|
| cellMic | 12 | 9 | cellMicIsOpen, cellMicIsAttached, 0x65336418, 0x7903400e, cellMicInit, cellMicClose, cellMicGetSignalState, 0xc414faa5, cellMicEnd, cellMicOpen, cellMicStart, cellMicStop |
| cellOskExtUtility | 1 | 0 | 0x8692fcd2 |
| cellUserInfo | 1 | 1 | cellUserInfoGetStat |

