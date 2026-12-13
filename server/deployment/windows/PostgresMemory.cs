namespace RokoRAG.Deploy;

// MiB throughout the reserve calculation. The resulting ceiling is rounded down
// once, so that an integral GiB choice can never consume the reserve.
internal sealed record PostgresMemory(uint TotalMiB, uint ReserveMiB, bool EvaluationProfile)
{
    internal uint Maximum => TotalMiB > ReserveMiB ? (TotalMiB - ReserveMiB) / 1024 : 0;
    internal uint Minimum => Maximum == 1 && EvaluationProfile ? 1u : 2u;
    internal uint Suggested => Maximum < Minimum ? 0 : Math.Clamp(TotalMiB / 4096, Minimum, Maximum);

    internal string Summary =>
        $"WSL: {TotalMiB:N0} MiB. Reserved for other services and guest overhead: {ReserveMiB:N0} MiB. " +
        (Maximum < Minimum ? $"Add at least {ReserveMiB + (EvaluationProfile ? 1024u : 2048u) - TotalMiB:N0} MiB of WSL RAM to fit a PostgreSQL budget for this profile." :
         Maximum == 1 ? $"PostgreSQL: 1 GiB. Suitable for evaluation workloads only. Add {ReserveMiB + 2048 - TotalMiB:N0} MiB of WSL RAM for 2 GiB." :
         $"PostgreSQL: {Minimum}–{Maximum} GiB (recommended {Suggested} GiB).");

    internal bool Allows(uint value) => value >= Minimum && value <= Maximum;

    internal static PostgresMemory Size(uint total, int pipelines, int parsing, int embedding,
        bool parsingGpu, bool embeddingGpu, bool audio, bool monitoring)
    {
        // Guest/kernel and base services, including the broker and identity service.
        // See the Windows sizing notes for component allowances and qualification limits.
        long reserve = 1024 + 1536 + (monitoring ? 1536 : 0);
        reserve += 64L * pipelines;
        reserve += (3072L + (parsingGpu ? 256 : 0)) * parsing;
        reserve += (2048L + (embeddingGpu ? 128 : 0)) * embedding;
        if (audio) reserve += 1024L * parsing;
        bool evaluation = pipelines == 4 && parsing == 1 && embedding == 1 &&
            !parsingGpu && !embeddingGpu && !audio && monitoring;
        return new(total, checked((uint)reserve), evaluation);
    }
}
