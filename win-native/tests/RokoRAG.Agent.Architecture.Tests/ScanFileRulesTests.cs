// SPDX-License-Identifier: GPL-3.0-only
// Copyright (c) 2026 Context B LLC

using RokoRAG.Agent.Storage;

namespace RokoRAG.Agent.Architecture.Tests;

public sealed class ScanFileRulesTests
{
    // Preserves file and relative path glob semantics.
    [Theory]
    [InlineData("*.pdf", "nested/REPORT.PDF", true)]
    [InlineData("*.pdf", "nested/readme.txt", false)]
    [InlineData("report[0-9].pdf", "nested/report2.pdf", true)]
    [InlineData("report[!0-9].pdf", "nested/report2.pdf", false)]
    [InlineData("report[!0-9].pdf", "nested/reportA.pdf", true)]
    [InlineData("a*.pdf", "a-folder/report.pdf", true)]
    [InlineData("reports/*.pdf", "reports/nested/one.pdf", true)]
    [InlineData("reports/*.pdf", "other/one.pdf", false)]
    [InlineData("*", ".vfi-root", false)]
    public void PreservesFileAndRelativePathGlobSemantics(string pattern, string path, bool expected)
    {
        var rules = new ScanFileRules(Guid.Empty, "JigWeb", [pattern], []);
        Assert.Equal(expected, rules.IncludesFile("JigWeb/" + path));
    }

    // Pushes safe masks into enumeration.
    [Fact]
    public void PushesSafeMasksIntoEnumeration()
    {
        Assert.Equal(["*.pdf"], new ScanFileRules(Guid.Empty, ".", ["*.pdf"], []).SearchPatterns);
        Assert.Equal(["*.pdf"], new ScanFileRules(Guid.Empty, ".", ["reports/*.pdf", "a*.pdf"], []).SearchPatterns);
        Assert.Equal(["README"], new ScanFileRules(Guid.Empty, ".", ["README"], []).SearchPatterns);
    }

    // Prunes only directories that cannot contain an included file.
    [Fact]
    public void PrunesOnlyDirectoriesThatCannotContainAnIncludedFile()
    {
        var reports = new ScanFileRules(Guid.Empty, "JigWeb", ["reports/*.pdf"], ["reports/cache/**"]);
        Assert.True(reports.CanVisitDirectory("JigWeb/reports"));
        Assert.True(reports.CanVisitDirectory("JigWeb/reports/nested"));
        Assert.False(reports.CanVisitDirectory("JigWeb/other"));
        Assert.False(reports.CanVisitDirectory("JigWeb/reports/cache"));
        var pdf = new ScanFileRules(Guid.Empty, "JigWeb", ["*.pdf"], ["cache", "**/build/**"]);
        Assert.True(pdf.CanVisitDirectory("JigWeb/cache"));
        Assert.False(pdf.CanVisitDirectory("JigWeb/build"));
        Assert.False(pdf.CanVisitDirectory("JigWeb/nested/build"));
    }
}
