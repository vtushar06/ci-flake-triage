# proposed issue comments - 2026-12-05

Drafts only. Nothing below has been posted and this tool has no code path
that can post. Matches marked needs-check failed the verbatim-error test
and must not be used without opening the logs first.
Designed failures and flakes with no retrievable log are omitted.

## draft 1: issue #26547  [needs-check]
match basis: name similarity only

```
this is still firing - 49 rerun-confirmed and 13 corroborated between 2026-06-02 and 2026-08-27:

    7 rerun-confirmed, 2 corroborated
    [FAIL] run basic podman commands [It] Basic ops

https://github.com/podman-container-tools/podman/actions/runs/31743511300/job/94595126203
https://github.com/podman-container-tools/podman/actions/runs/31723951112/job/94531471286
https://github.com/podman-container-tools/podman/actions/runs/31526941085/job/93900539391

    3 rerun-confirmed, 3 corroborated
    [FAIL] podman machine start [It] start simple machine

https://github.com/podman-container-tools/podman/actions/runs/32499170869/job/96827744784
https://github.com/podman-container-tools/podman/actions/runs/32147262349/job/95749965975
https://github.com/podman-container-tools/podman/actions/runs/31736927193/job/94575465813

    6 rerun-confirmed, 0 corroborated
    not ok |N| podman run --timeout - basic test

https://github.com/podman-container-tools/podman/actions/runs/29951636314/job/89032376797
https://github.com/podman-container-tools/podman/actions/runs/29887045047/job/88820730114
https://github.com/podman-container-tools/podman/actions/runs/28386372906/job/84103920728

    4 rerun-confirmed, 1 corroborated
    [FAIL] podman machine init [It] simple init with start

https://github.com/podman-container-tools/podman/actions/runs/31527128471/job/93903188389
https://github.com/podman-container-tools/podman/actions/runs/30439915771/job/90539504273
https://github.com/podman-container-tools/podman/actions/runs/29864837683/job/88763915017

    4 rerun-confirmed, 1 corroborated
    [FAIL] podman machine start [It] start machine already started

https://github.com/podman-container-tools/podman/actions/runs/32766359585/job/97560430153
https://github.com/podman-container-tools/podman/actions/runs/31815968757/job/94823541131
https://github.com/podman-container-tools/podman/actions/runs/31737992705/job/94578080418

    4 rerun-confirmed, 1 corroborated
    [FAIL] run cp commands [It] podman machine cp

https://github.com/podman-container-tools/podman/actions/runs/33064912684/job/98495341304
https://github.com/podman-container-tools/podman/actions/runs/31839624435/job/94918068109
https://github.com/podman-container-tools/podman/actions/runs/28935304775/job/85921826248

    2 rerun-confirmed, 2 corroborated
    [FAIL] podman machine start [It] machine init --now with --update-connection

https://github.com/podman-container-tools/podman/actions/runs/32176110300/job/95842744429
https://github.com/podman-container-tools/podman/actions/runs/30867083551/job/91863131596
https://github.com/podman-container-tools/podman/actions/runs/29750005422/job/88393962328

    4 rerun-confirmed, 0 corroborated
    [FAIL] podman machine start [It] machine start with --update-connection

https://github.com/podman-container-tools/podman/actions/runs/32112652038/job/95694175563
https://github.com/podman-container-tools/podman/actions/runs/27567168948/job/81496155228
https://github.com/podman-container-tools/podman/actions/runs/27228695607/job/80404263892

    2 rerun-confirmed, 2 corroborated
    not ok |N| podman import

https://github.com/podman-container-tools/podman/actions/runs/31074585833/job/92531282514
https://github.com/podman-container-tools/podman/actions/runs/30837238524/job/91767450162
https://github.com/podman-container-tools/podman/actions/runs/28235515272/job/83650468565

    3 rerun-confirmed, 0 corroborated
    [FAIL] podman machine init [It] machine init with rosetta=false

https://github.com/podman-container-tools/podman/actions/runs/31581038263/job/94391005025
https://github.com/podman-container-tools/podman/actions/runs/29266342140/job/86875166745
https://github.com/podman-container-tools/podman/actions/runs/27634669561/job/81720163453

    2 rerun-confirmed, 1 corroborated
    [FAIL] podman machine init [It] machine init with volume

https://github.com/podman-container-tools/podman/actions/runs/32247003769/job/96052522896
https://github.com/podman-container-tools/podman/actions/runs/29251782488/job/86823930848
https://github.com/podman-container-tools/podman/actions/runs/28243007515/job/83676802337

    3 rerun-confirmed, 0 corroborated
    [FAIL] run basic podman commands [It] Volume ops

https://github.com/podman-container-tools/podman/actions/runs/32230273467/job/96001346466
https://github.com/podman-container-tools/podman/actions/runs/32020151720/job/95360843847
https://github.com/podman-container-tools/podman/actions/runs/28966758980/job/85953986420

    2 rerun-confirmed, 0 corroborated
    [FAIL] podman machine restart [It] should restart a running machine

https://github.com/podman-container-tools/podman/actions/runs/31940549513/job/95389967672
https://github.com/podman-container-tools/podman/actions/runs/30438351416/job/90533766454

    1 rerun-confirmed, 0 corroborated
    [FAIL] podman machine init [It] machine init with swap

https://github.com/podman-container-tools/podman/actions/runs/29594863051/job/87934605148

    1 rerun-confirmed, 0 corroborated
    [FAIL] podman machine stop [It] Stop running machine

https://github.com/podman-container-tools/podman/actions/runs/28953559509/job/85908396136

    1 rerun-confirmed, 0 corroborated
    [FAIL] run cp commands [It] podman cp

https://github.com/podman-container-tools/podman/actions/runs/28386372906/job/84326168340

```

## draft 2: issue #23871  [needs-check]
match basis: name similarity only

```
this is still firing - 38 rerun-confirmed and 4 corroborated between 2026-06-02 and 2026-08-17:

    35 rerun-confirmed, 4 corroborated
    not ok |N| podman healthcheck

https://github.com/podman-container-tools/podman/actions/runs/32064146201/job/95495972930
https://github.com/podman-container-tools/podman/actions/runs/31804911176/job/94787336127
https://github.com/podman-container-tools/podman/actions/runs/31804911176/job/94787335903

    3 rerun-confirmed, 0 corroborated
    not ok |N| podman kube play healthcheck should wait initialDelaySeconds before updating status

https://github.com/podman-container-tools/podman/actions/runs/28400339446/job/84249044760
https://github.com/podman-container-tools/podman/actions/runs/27761210888/job/82162201703
https://github.com/podman-container-tools/podman/actions/runs/26838861389/job/79141912830

```

## draft 3: issue #29641  [needs-check]
match basis: name similarity only

```
this is still firing - 15 rerun-confirmed and 2 corroborated between 2026-06-08 and 2026-08-26:

    13 rerun-confirmed, 2 corroborated
    [FAIL] Podman rmi [It] podman image rm - concurrent with shared layers

https://github.com/podman-container-tools/podman/actions/runs/32973631956/job/98197170457
https://github.com/podman-container-tools/podman/actions/runs/32421531208/job/96597389551
https://github.com/podman-container-tools/podman/actions/runs/32065520074/job/95499929634

    2 rerun-confirmed, 0 corroborated
    not ok |N| podman images with concurrent removal

https://github.com/podman-container-tools/podman/actions/runs/28954878189/job/85914021453
https://github.com/podman-container-tools/podman/actions/runs/28105923446/job/83222545626

```

## draft 4: issue #17288  [needs-check]
match basis: name similarity only

```
this is still firing - 12 rerun-confirmed and 4 corroborated between 2026-06-01 and 2026-08-24:

    5 rerun-confirmed, 3 corroborated
    not ok [N] podman network reload

https://github.com/podman-container-tools/podman/actions/runs/32455184231/job/96693408631
https://github.com/podman-container-tools/podman/actions/runs/32176110300/job/95842746104
https://github.com/podman-container-tools/podman/actions/runs/31388391879/job/93457200292

    5 rerun-confirmed, 1 corroborated
    not ok [N] podman network create

https://github.com/podman-container-tools/podman/actions/runs/32766359585/job/97560433074
https://github.com/podman-container-tools/podman/actions/runs/31918298937/job/95369796484
https://github.com/podman-container-tools/podman/actions/runs/31821560606/job/95364540184

    2 rerun-confirmed, 0 corroborated
    not ok |N| podman network - basic tests

https://github.com/podman-container-tools/podman/actions/runs/28859749868/job/85596539435
https://github.com/podman-container-tools/podman/actions/runs/28110037126/job/83236596977

```

## draft 5: issue #24598  [needs-check]
match basis: name similarity only

```
this is still firing - 16 rerun-confirmed and 0 corroborated between 2026-06-01 and 2026-08-19:

    11 rerun-confirmed, 0 corroborated
    not ok |N| quadlet - image tag

https://github.com/podman-container-tools/podman/actions/runs/32201573147/job/95918651934
https://github.com/podman-container-tools/podman/actions/runs/31737992705/job/94578081847
https://github.com/podman-container-tools/podman/actions/runs/31171540579/job/92847046566

    4 rerun-confirmed, 0 corroborated
    not ok |N| podman commit --pause default

https://github.com/podman-container-tools/podman/actions/runs/32030751328/job/95718879646
https://github.com/podman-container-tools/podman/actions/runs/29804524375/job/88658985821
https://github.com/podman-container-tools/podman/actions/runs/29722815042/job/88290264778

    1 rerun-confirmed, 0 corroborated
    [FAIL] Podman commit [It] podman commit container with --squash

https://github.com/podman-container-tools/podman/actions/runs/26774345612/job/78923365947

```

## draft 6: issue #28868  [needs-check]
match basis: name similarity only

```
this is still firing - 14 rerun-confirmed and 0 corroborated between 2026-06-02 and 2026-07-21:

    14 rerun-confirmed, 0 corroborated
    [FAIL] Podman prune [It] podman system prune --build clean up after terminated build

https://github.com/podman-container-tools/podman/actions/runs/29855416313/job/88720453002
https://github.com/podman-container-tools/podman/actions/runs/29804524375/job/88658986177
https://github.com/podman-container-tools/podman/actions/runs/28935304775/job/85845987196

```

## draft 7: issue #21560  [needs-check]
match basis: name similarity only

```
this is still firing - 10 rerun-confirmed and 1 corroborated between 2026-06-01 and 2026-08-03:

    8 rerun-confirmed, 1 corroborated
    not ok |N| podman kube play --wait with siginterrupt

https://github.com/podman-container-tools/podman/actions/runs/30792372012/job/91620696035
https://github.com/podman-container-tools/podman/actions/runs/28865255697/job/85616447594
https://github.com/podman-container-tools/podman/actions/runs/28393177956/job/84138570083

    1 rerun-confirmed, 0 corroborated
    [FAIL] TOP-LEVEL [AfterEach] Podman kube play test with reserved Seccomp annotation in yaml

https://github.com/podman-container-tools/podman/actions/runs/28076217937/job/83121774109

    1 rerun-confirmed, 0 corroborated
    not ok |N| quadlet kube - start error

https://github.com/podman-container-tools/podman/actions/runs/26753665184/job/78849158893

```

## draft 8: issue #24223  [needs-check]
match basis: name similarity only

```
this is still firing - 7 rerun-confirmed and 1 corroborated between 2026-06-11 and 2026-08-14:

    5 rerun-confirmed, 1 corroborated
    not ok |N| podman mount - basic test

https://github.com/podman-container-tools/podman/actions/runs/30448596291/job/90566731269
https://github.com/podman-container-tools/podman/actions/runs/29334647643/job/87093007171
https://github.com/podman-container-tools/podman/actions/runs/28453915123/job/84325326565

    1 rerun-confirmed, 0 corroborated
    not ok |N| podman mount no-dereference

https://github.com/podman-container-tools/podman/actions/runs/31304615246/job/93492863484

    1 rerun-confirmed, 0 corroborated
    not ok |N| podman run --mount image

https://github.com/podman-container-tools/podman/actions/runs/31791336061/job/94741859454

```

## draft 9: issue #24571  [needs-check]
match basis: name similarity only

```
this is still firing - 8 rerun-confirmed and 0 corroborated between 2026-06-02 and 2026-07-07:

    4 rerun-confirmed, 0 corroborated
    not ok [N] podman checkpoint/restore - publish with default_host_ips

https://github.com/podman-container-tools/podman/actions/runs/28900742724/job/85821127334
https://github.com/podman-container-tools/podman/actions/runs/27968347032/job/82769695234
https://github.com/podman-container-tools/podman/actions/runs/27511610790/job/81313178888

    1 rerun-confirmed, 0 corroborated
    [FAIL] Podman checkpoint [It] podman checkpoint and restore container with different port mappings

https://github.com/podman-container-tools/podman/actions/runs/27836991154/job/82388344822

    1 rerun-confirmed, 0 corroborated
    [FAIL] Podman checkpoint [It] podman checkpoint and restore containers with --print-stats

https://github.com/podman-container-tools/podman/actions/runs/27913083794/job/82594038875

    1 rerun-confirmed, 0 corroborated
    [FAIL] Podman checkpoint [It] podman restore container with tcp-close

https://github.com/podman-container-tools/podman/actions/runs/26839361514/job/79143434716

    1 rerun-confirmed, 0 corroborated
    not ok |N| podman checkpoint/restore ip and mac handling

https://github.com/podman-container-tools/podman/actions/runs/27027638409/job/79772781919

```

## draft 10: issue #19048  [needs-check]
match basis: name similarity only

```
this is still firing - 7 rerun-confirmed and 0 corroborated between 2026-06-04 and 2026-08-11:

    2 rerun-confirmed, 0 corroborated
    [FAIL] Podman port [It] podman port -l nginx

https://github.com/podman-container-tools/podman/actions/runs/27344698797/job/80826201650
https://github.com/podman-container-tools/podman/actions/runs/26984259946/job/79631087749

    2 rerun-confirmed, 0 corroborated
    [FAIL] Podman port [It] podman port multiple ports

https://github.com/podman-container-tools/podman/actions/runs/29251782488/job/86823932483
https://github.com/podman-container-tools/podman/actions/runs/28440487178/job/84278995120

    1 rerun-confirmed, 0 corroborated
    [FAIL] Podman port [It] podman port -a nginx

https://github.com/podman-container-tools/podman/actions/runs/27830092014/job/82387034506

    1 rerun-confirmed, 0 corroborated
    [FAIL] Podman port [It] podman port -l port nginx

https://github.com/podman-container-tools/podman/actions/runs/28235515272/job/83677259026

    1 rerun-confirmed, 0 corroborated
    [FAIL] Podman port [It] podman port nginx by name

https://github.com/podman-container-tools/podman/actions/runs/31527128471/job/93903189328

```

## draft 11: issue #22551  [needs-check]
match basis: name similarity only

```
this is still firing - 6 rerun-confirmed and 0 corroborated between 2026-06-23 and 2026-08-17:

    3 rerun-confirmed, 0 corroborated
    [FAIL] podman machine start [It] start two machines in parallel

https://github.com/podman-container-tools/podman/actions/runs/31408636467/job/93527815162
https://github.com/podman-container-tools/podman/actions/runs/30453491397/job/92483295084
https://github.com/podman-container-tools/podman/actions/runs/28945086379/job/85878537653

    2 rerun-confirmed, 0 corroborated
    [FAIL] podman machine rm [It] Remove running machine

https://github.com/podman-container-tools/podman/actions/runs/32066350407/job/95503029568
https://github.com/podman-container-tools/podman/actions/runs/28018244538/job/82929284929

    1 rerun-confirmed, 0 corroborated
    [FAIL] podman machine rm [It] Remove machine sharing ssh key with another machine

https://github.com/podman-container-tools/podman/actions/runs/31791336061/job/94741858012

```

## draft 12: issue #23682  [needs-check]
match basis: name similarity only

```
this is still firing - 4 rerun-confirmed and 0 corroborated between 2026-06-15 and 2026-08-21:

    3 rerun-confirmed, 0 corroborated
    not ok |N| podman logs - --since --follow journald

https://github.com/podman-container-tools/podman/actions/runs/32443031466/job/96659416664
https://github.com/podman-container-tools/podman/actions/runs/30212318756/job/90182811277
https://github.com/podman-container-tools/podman/actions/runs/27805784577/job/82285974530

    1 rerun-confirmed, 0 corroborated
    not ok |N| podman logs - --until --follow journald

https://github.com/podman-container-tools/podman/actions/runs/27561843552/job/81482563198

```

## draft 13: issue #10927  [needs-check]
match basis: name similarity only

```
this is still firing - 3 rerun-confirmed and 0 corroborated between 2026-06-11 and 2026-08-04:

    1 rerun-confirmed, 0 corroborated
    [FAIL] Podman checkpoint [It] podman checkpoint and run exec in restored container

https://github.com/podman-container-tools/podman/actions/runs/29669404249/job/88146661823

    1 rerun-confirmed, 0 corroborated
    not ok |N| podman cp file from container to container

https://github.com/podman-container-tools/podman/actions/runs/30935846673/job/92123847308

    1 rerun-confirmed, 0 corroborated
    not ok |N| podman cp file from container to host

https://github.com/podman-container-tools/podman/actions/runs/27363190795/job/80857478161

```

## draft 14: issue #22843  [needs-check]
match basis: name similarity only

```
this is still firing - 3 rerun-confirmed and 0 corroborated between 2026-06-17 and 2026-08-13:

    2 rerun-confirmed, 0 corroborated
    [FAIL] run podman API test calls [It] client connect to machine socket

https://github.com/podman-container-tools/podman/actions/runs/31737992705/job/94578080487
https://github.com/podman-container-tools/podman/actions/runs/27722542504/job/82012714209

    1 rerun-confirmed, 0 corroborated
    [FAIL] run podman API test calls [It] curl connect to machine socket

https://github.com/podman-container-tools/podman/actions/runs/28531319945/job/84586665116

```

