# Código-fonte correspondente — Nintendo 3DS

Este repositório contém a fonte, os patches, os avisos e os scripts do
componente Nintendo 3DS distribuído pelo EmuOrbit Advance. A tag
`gpl-source-2026-09-26` preserva o componente anterior. A tag
`gpl-source-2026-10-07-cache-recovery` acrescenta somente a correção do cache
Vulkan para restauração de títulos com ID zero e sua receita/pins. A publicação
da fonte não é publicação de APK nem certificação de toda a interface do app.

ROMs, homebrew, BIOS, firmware, chaves, saves, credenciais, telemetria e
binários pré-compilados não fazem parte deste pacote de fonte.

## Atualização nativa de 26/11/2026

A tag `gpl-source-2026-11-26-shutdown-recovery` acrescenta três correções que só
agem ao fechar o jogo ou quando o Vulkan já falhou: as threads de conexão do
Download Play param antes de o core liberar os serviços (antes, uma delas podia
ler um serviço já liberado); as threads de trabalho não perdem o aviso de parada
(antes, o fechamento podia travar); e uma falha na espera de fences Vulkan
termina o trabalho pendente em vez de abortar o core. Não altera serialização,
identidade, dados internos, cache de shaders, anúncios ou controles.

A receita padrão agora usa `vulkanFenceWaitRecoveryCore`, sobre
`workerStopRecoveryCore`, `dlpShutdownRecoveryCore` e
`vulkanPipelineRecoveryCore`. O core tem **23.163.528 bytes** e SHA-256
`a1b8f741c74102bbc1272e78b260194654cafcc1f354f284b09411f597ba0afd`, também só
nos caminhos absolutos de `canonicalWorkPaths`. As opções
`-PreviousFenceWaitBaseline`, `-PreviousWorkerStopBaseline` e
`-PreviousDlpBaseline` reconstroem as camadas anteriores. Os testes
`scripts/test-nintendo3ds-dlp-shutdown.py`, `scripts/test-nintendo3ds-worker-stop.py`
e `scripts/test-nintendo3ds-fence-wait-recovery.py` exigem fonte/ferramentas
pinadas e um aparelho Android autorizado, sem jogos comerciais ou rede.

O limite do escopo compartilhado/host continua o mesmo. A tag imutável e
`nativeShutdownRecovery` identificam esta derivação, sem APK/AAB ou arquivos
de usuários.

## Atualização nativa de 24/11/2026

A tag `gpl-source-2026-11-24-pipeline-recovery` acrescenta a proteção para a
falha de criação de um pipeline gráfico Vulkan. Antes, essa falha abortava o
core; agora o desenho afetado é pulado e o core continua. O caminho normal e o
patch de 20/11 continuam preservados. Não altera serialização, identidade,
dados internos, anúncios ou controles. A causa da falha do driver não foi
demonstrada.

A receita padrão agora usa `vulkanPipelineRecoveryCore`, sobre
`vulkanDisplayRecoveryCore`. O core tem **23.160.096 bytes** e SHA-256
`239a490f6bec6d22dcd7f360c96fb0da5f809e1402f5b8573578390366408309`.
Ele só reproduz esse hash nos caminhos absolutos registrados em
`canonicalWorkPaths`, porque os sufixos de símbolos do ThinLTO entram no
Build ID. A opção `-PreviousPipelineBaseline` reconstrói o pin de 20/11. O teste
`scripts/test-nintendo3ds-pipeline-unavailable.py` exige fonte/ferramentas
pinadas e um aparelho Android autorizado, sem jogos ou rede.

O limite do escopo compartilhado/host continua o mesmo. A tag imutável e
`nativePipelineRecovery` identificam esta derivação, sem APK/AAB ou arquivos
de usuários.

## Atualização nativa de 20/11/2026

A tag `gpl-source-2026-11-20-display-recovery` acrescenta a proteção para uma
imagem de apresentação indisponível. O caminho normal é preservado; o caminho
sem imagem apresenta uma saída inicializada e permite a recuperação posterior.
Não altera serialização, identidade, dados internos, anúncios ou controles.
A causa da indisponibilidade e a pouca RAM não foram demonstradas.

A receita padrão agora usa `vulkanDisplayRecoveryCore`, preservando os registros
`referenceBuild` e `playQualityRecoveryCore`. O core tem **23.158.488 bytes** e
SHA-256 `cf31885cf71c89ab64226da79507d0f4fa7fd3b8efd338ee4dd8d1ed523dba56`.
Os caminhos de debug de build e NDK são normalizados somente nesta receita;
o build antigo recompilado fora da árvore diferiu apenas na nota de Build ID.
Não foi reclassificado como uma reprodução exata do binário antigo.

A opção `-PreviousDisplayBaseline` conserva a receita anterior. Use uma fonte
limpa para ela; um checkout já alterado para o novo renderer será recusado pelo
pin antigo. Os testes controlados extraem os corpos reais do renderer; exigem
fonte/ferramentas pinadas e um aparelho Android autorizado, sem jogos ou rede.
Não substituem validação de driver, saves ou do Xiaomi do incidente.

O escopo compartilhado/host continua com o limite descrito no SOURCE_REFRESH.
Esta publicação contém fonte, sem APK/AAB ou arquivos de usuários. A tag imutável e `nativeDisplayRecovery` identificam esta derivação;
os notices finais da aplicação vinculam o commit publicado separadamente.

## Composição da fonte

- `third_party/azahar`: Azahar 2126.0 em
  `fbd3fb02f71e5f9ed5134037fd59bad96c7d2b8a`, incluindo submódulos recursivos;
- `nintendo3dscore`: frontend Android/JNI/Vulkan, feature dinâmica, testes,
  controles e recursos que acompanham o runtime distribuído;
- `nintendo3dscore/patches`, `config` e `scripts`: patches, aquisição,
  auditorias, SBOM e validações de release;
- `app/src/main/cpp/bridge` e `cmake/protected_symbols.cmake`: fontes de
  integração compartilhada exigidas pelo bootstrap;
- [EmuOrbit Advance, tag `gpl-source-2026-09-26`](https://github.com/MateusSouzaAlves/EmuOrbit-Advance/tree/gpl-source-2026-09-26): fonte canônica do host Android e
  da integração final do feature.

O componente combinado é disponibilizado sob **GPL-3.0-or-later**. A licença
e a evidência de cada dependência vinculada estão no SBOM e no índice de
avisos em `nintendo3dscore/compliance`.

## Obter e reproduzir o core

Após clonar, inicialize os upstreams:

```bash
git submodule update --init --recursive
```

Ou obtenha uma cópia limpa do Azahar:

```powershell
.\scripts\acquire-nintendo3ds-source.ps1 -Destination .\third_party\azahar
```

Para construir o core ARM64, use Android NDK `27.3.13750724`, CMake `3.30.3`,
Ninja `1.10.2`, Python 3 e Git:

```powershell
.\scripts\build-nintendo3ds-reference-core.ps1 `
  -AzaharSource .\third_party\azahar `
  -NdkRoot C:\Android\Sdk\ndk\27.3.13750724 `
  -CMakeRoot C:\Android\Sdk\cmake\3.30.3 `
  -Ninja C:\Android\Sdk\cmake\3.30.3\bin\ninja.exe `
  -OutputDirectory .\out
```

A referência anterior auditada era `out/azahar_libretro.so`, com 23.157.736 bytes e
SHA-256 `2ac57376fb096e7e35614eee8cd073bca99804efbe8d7306e49e2de005b57061`.
O registro `referenceBuild` conserva a evidência histórica do core anterior;
`playQualityRecoveryCore` fixa o artefato corrigido e o único patch adicional.
ABI, commit Azahar, dependências, alinhamento de 16 KiB e hardening permanecem.
Seis cápsulas do core anterior foram restauradas em processos separados com
120 frames novos em testes privados; não certificam partidas completas ou
todas as versões históricas de estado. O APK/AAB normal continua sujeito
aos gates de release do projeto. Nenhuma mídia/estado/credencial de teste
é publicada nesta atualização, nem código novo de telas, Room ou analytics.

## Fonte correspondente e publicação

`CORRESPONDING_SOURCE.json` identifica a composição e a tag de fonte. Antes
de distribuir um novo AAB, atualize a fonte, publique uma tag, registre a URL,
tag e hashes no repositório do app e preserve o acesso público enquanto o
binário correspondente estiver disponível. A ausência de uma ROM ou de um
binário pré-compilado neste repositório não limita os direitos concedidos pela
GPL sobre o software aqui documentado.


## Component source refresh — 2026-10-24

This tip updates the component sources/recipes identified in the source
snapshot manifest. Older tags/commits remain historical snapshots. It does
not assert that this entire current snapshot was the source of an earlier
Play release, and does not certify the closed combined app or publish its
remaining private host. References above to older artifact hashes or private
application tags retain historical scope; they are not publicly available
host-source substitutes. See SOURCE_REFRESH.md and releases/component-source-2026-10-24/manifest.json.


## Hotfix source candidate 0.3.27 / 32

The `component-source-0.3.27-2026-10-24` snapshot accepts the existing `n3ds-archive-v1` game identity in settings/launch and virtual control profiles. It preserves the earlier source snapshots and the pinned native core. It is a component-source publication, not confirmation of Play availability or a legal conclusion for the combined application.

Verify this checkout with `python -B scripts/verify-source-snapshot.py`. To verify an older source snapshot, first check out its preserved tag.

## Vulkan fence lifetime

The `gpl-source-2026-11-27-fence-lifetime` snapshot updates the pinned Azahar recipe. A failed reset retires the completed fence and a failed wait keeps the submission pending until completion or device loss. Once a loss is reported, the core stops Vulkan submissions and releases its fences without advancing the completed tick. The earlier source tags continue to identify their original cores.

## Vulkan shader cache recovery

Tag `gpl-source-2026-11-29-vulkan-cache-recovery` records the Azahar patch and
build recipe for recovering complete shader records after an interrupted
append. The Vulkan driver cache is staged in the same directory and replaces
the previous file after a successful write and close. The patch preserves the
cache format and recognizes the preceding shader source hash for this exact
transport-only change.

Start from a clean checkout of the pinned recursive Azahar sources. Use the
reference command above with `-VulkanCacheRecoveryCandidate` to build this
variant. The recipe verifies the exact patch and the SHA-256 of the stripped
native core. Previous tags continue to identify their original core builds.
