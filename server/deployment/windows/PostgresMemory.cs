namespace RokoRAG.Deploy;

// The guest, reserve, recommendation and runtime limit share the same MiB unit.
internal sealed record PostgresMemory(uint TotalMiB, long ReserveMiB, uint EmbeddingBudget, uint RecommendedEmbedding)
{
    internal const int SizingVersion = 2;
    // CPU peaks plus the qualification margin. See wslc-postgres-memory.md.
    internal const int EmbeddingReplicaMiB = 2598;
    internal const int AdditionalEmbeddingSlotMiB = 1382;
    internal const uint DefaultEmbeddingMiB = 2048;
    internal uint Maximum => (uint)Math.Max(0L, TotalMiB - ReserveMiB);
    internal uint Suggested => Math.Min(TotalMiB, Math.Max(2048u, Math.Min(TotalMiB / 4, Maximum)));
    internal string Summary =>
        $"WSL: {TotalMiB:N0} MiB. Budgeted for other services and guest overhead: {ReserveMiB:N0} MiB. " +
        $"Remaining after those budgets: {Maximum:N0} MiB. Suggested PostgreSQL budget: {Suggested:N0} MiB. " +
        "We recommend 2,048 MiB or more for PostgreSQL in production. Evaluation workloads can use less.";
    internal string EmbeddingGuidance =>
        $"Your embedding budget is {EmbeddingBudget:N0} MiB. We recommend 2,048 MiB or more for local embedding in production. " +
        "Evaluation workloads can use less. Larger models and concurrent requests may need more memory. " +
        $"Estimated allowance with headroom for this configuration: {RecommendedEmbedding:N0} MiB.";
    internal string EmbeddingWarning => EmbeddingBudget < DefaultEmbeddingMiB ? EmbeddingGuidance : "";
    internal string Advice(uint value)
    {
        string advice = value < 2048 ? " The selected PostgreSQL budget is below the production recommendation." : "";
        if (value > Maximum) advice += " Other services may have less memory under load.";
        if (ReserveMiB + 2048 > TotalMiB)
            advice += $" Adding {ReserveMiB + 2048 - TotalMiB:N0} MiB to WSL would accommodate the other budgets and 2,048 MiB for PostgreSQL.";
        return advice;
    }

    // Docker rejects container limits below 6 MiB before PostgreSQL can start.
    internal const uint ContainerMinimumMiB = 6;
    internal bool Allows(uint value) => value >= ContainerMinimumMiB && value <= TotalMiB;

    // The deployment renderer packs equal-sized replicas with up to four slots.
    internal static (int Replicas, int Workers) ReplicaLayout(int slots)
    {
        int workers = Enumerable.Range(1, 4).Last(n => slots % n == 0);
        return (slots / workers, workers);
    }

    internal static PostgresMemory Size(uint total, int pipelines, int parsing, int embedding,
        bool parsingGpu, bool embeddingGpu, bool audio, bool monitoring, bool legacyEmbedding = false, uint? embeddingBudget = null)
    {
        // Guest/kernel and base services, including the broker and identity service.
        // See the Windows sizing notes for component allowances and qualification limits.
        long reserve = 1024 + 1536 + (monitoring ? 1536 : 0);
        reserve += 64L * pipelines;
        reserve += (3072L + (parsingGpu ? 256 : 0)) * parsing;
        var (replicas, _) = ReplicaLayout(embedding);
        long embeddingReserve = replicas * (long)EmbeddingReplicaMiB +
            (embedding - replicas) * (long)AdditionalEmbeddingSlotMiB;
        // GPU host memory has not been qualified. Retain the previous per-slot
        // floor and device overhead; a GPU selection must not bypass the CPU reserve.
        long previousReserve = 2048L * embedding;
        if (embeddingGpu) embeddingReserve = Math.Max(embeddingReserve, previousReserve) + 128L * embedding;
        uint budget = embeddingBudget ?? checked((uint)(legacyEmbedding
            ? previousReserve + (embeddingGpu ? 128L * embedding : 0) : embeddingReserve));
        reserve += budget;
        if (audio) reserve += 1024L * parsing;
        return new(total, reserve, budget, checked((uint)embeddingReserve));
    }
}
