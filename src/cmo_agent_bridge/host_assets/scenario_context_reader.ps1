param(
    [Parameter(Mandatory = $true)]
    [string]$GameRoot,

    [Parameter(Mandatory = $true)]
    [string]$ScenarioPath,

    [string]$PlayerSideGuid,
    [switch]$SavedSnapshot,
    [int]$Offset = 0,
    [int]$Limit = 100,
    [string]$Section = 'all'
)

$ErrorActionPreference = "Stop"
[Console]::OutputEncoding = New-Object System.Text.UTF8Encoding($false)

function Write-JsonResult {
    param(
        [Parameter(Mandatory = $true)]
        [object]$Value
    )

    [Console]::Out.Write(($Value | ConvertTo-Json -Compress -Depth 10))
}

function Field($Node, $Key) {
    $child = $Node.SelectSingleNode($Key)
    if ($null -ne $child) { return $child.InnerText.Trim() }
    return ''
}

function Number($Node, $Key) {
    $value = Field $Node $Key
    if ($value -ne '') {
        return [double]::Parse($value, [Globalization.CultureInfo]::InvariantCulture)
    }
    return $null
}

function Point($Node) {
    return [ordered]@{
        guid = Field $Node 'ID'
        name = Field $Node 'Name'
        latitude = Number $Node 'Lat'
        longitude = Number $Node 'Lon'
    }
}

function DateText($Value) {
    if ($Value -ne '') { return [datetime]::FromBinary([long]$Value).ToString('s') }
    return $null
}

function Flag($Node, $Key) {
    switch (Field $Node $Key) {
        'true' { return $true }
        'false' { return $false }
        '1' { return $true }
        '0' { return $false }
    }
    return $null
}

function SavedIds($Node, $Key) {
    $list = $Node.SelectSingleNode($Key)
    if ($null -ne $list) {
        $ids = New-Object Collections.Generic.List[string]
        foreach ($entry in $list.ChildNodes) {
            if ($entry.InnerText.Trim()) { $ids.Add($entry.InnerText.Trim()) }
        }
        return ,$ids.ToArray()
    }
    return $null
}

function SavedOperation($Side) {
    $op = $Side.SelectSingleNode('Operation')
    if ($null -eq $op) { return $null }
    $h = Field $op 'HHourMissionTime'
    $l = Field $op 'LHourMissionTime'
    # Windows PowerShell serializes an empty pipeline as {} instead of null.
    $hTime = $null
    $lTime = $null
    if ($h -and $h -ne '0') { $hTime = DateText $h }
    if ($l -and $l -ne '0') { $lTime = DateText $l }
    return [ordered]@{
        h_hour = $hTime
        l_hour = $lTime
        h_hour_mission_guid = Field $op 'HHourMissionID'
        l_hour_mission_guid = Field $op 'LHourMissionID'
        relative = Flag $op 'H_LHourAreRelative'
    }
}

function SavedUnits($Root, $Side, [ref]$Incomplete) {
    # The top level is an ordered roster, not necessarily a list of definitions.
    # CMO sometimes serializes a lead in its group and leaves only its ID here.
    $roster = [ordered]@{}
    $definitions = @{}
    $conflicts = @{}
    $sideId = Field $Side 'ID'
    $sideName = Field $Side 'Name'
    $top = $Root.SelectNodes('ActiveUnits/*')
    foreach ($node in $top) {
        $id = Field $node 'ID'
        if (!$id) { $Incomplete.Value = $true; continue }
        if (!$roster.Contains($id)) { $roster[$id] = $node.LocalName }
        elseif ($roster[$id] -ne $node.LocalName) { $conflicts[$id] = $true }
    }
    # Do not adopt nested-only objects (cargo, old tracks, etc.) or inherit a
    # parent's side. Prefer a full top-level definition when both are present.
    foreach ($node in ($top + $Root.SelectNodes('ActiveUnits/Group/GroupLead/*'))) {
        $id = Field $node 'ID'
        if (!$id -or !$roster.Contains($id)) { continue }
        $owner = Field $node 'Side'
        if (!$owner) { continue }
        if ($node.LocalName -ne $roster[$id]) { $conflicts[$id] = $true; continue }
        $ours = $owner -eq $sideId -or $owner -eq $sideName
        if ($definitions.ContainsKey($id)) {
            if ($ours -ne ($null -ne $definitions[$id])) { $conflicts[$id] = $true }
            continue
        }
        $definitions[$id] = if ($ours) { $node } else { $null }
    }
    foreach ($id in $roster.Keys) {
        if (!$definitions.ContainsKey($id) -or $conflicts[$id]) {
            $Incomplete.Value = $true
        }
        elseif ($null -ne $definitions[$id]) { $definitions[$id] }
    }
}

function SavedData($Root, $Side, [ref]$Incomplete) {
    $units = New-Object Collections.Generic.List[object]
    $points = New-Object Collections.Generic.List[object]
    $missions = New-Object Collections.Generic.List[object]
    $byId = @{}
    $unitCount = 0
    $missionCount = 0
    $pointCount = 0
    foreach ($node in (SavedUnits $Root $Side $Incomplete)) {
        $unitCount++
        if ($Section -notin 'all','units' -or $unitCount -le $Offset -or $units.Count -ge $Limit) { continue }
        $units.Add([ordered]@{
            guid = Field $node 'ID'
            name = Field $node 'Name'
            kind = $node.LocalName
            dbid = Field $node 'DBID'
            latitude = Number $node 'Lat'
            longitude = Number $node 'Lon'
            mission_guid = Field $node 'AssignedMission'
            allow_multi_mission = Flag $node 'AllowMultiMission'
            mission_queue = SavedIds $node 'AssignedMissionsQueue'
        })
    }
    foreach ($node in $Side.SelectNodes('ReferencePoints/RPoint')) {
        $pointCount++
        $point = Point $node
        if ($point.guid) { $byId[$point.guid] = $point }
        if ($Section -in 'all','points' -and $pointCount -gt $Offset -and $points.Count -lt $Limit) {
            $points.Add($point)
        }
    }
    foreach ($node in $Side.SelectNodes('Missions/*')) {
        $missionCount++
        if ($Section -notin 'all','missions' -or $missionCount -le $Offset -or $missions.Count -ge $Limit) { continue }
        $paths = New-Object Collections.Generic.List[object]
        foreach ($area in $node.SelectNodes('*[RPoint]')) {
            $vertices = New-Object Collections.Generic.List[object]
            foreach ($rp in $area.SelectNodes('RPoint')) {
                $key = Field $rp 'ID'
                if ($key -and $byId.ContainsKey($key)) { $vertices.Add($byId[$key]) }
                else { $vertices.Add((Point $rp)) }
            }
            $paths.Add([ordered]@{kind = $area.LocalName; points = $vertices.ToArray()})
        }
        $flights = New-Object Collections.Generic.List[object]
        foreach ($flight in $node.SelectNodes('FlightList/Flight')) {
            $flights.Add([ordered]@{
                guid = Field $flight 'ID'
                callsign = Field $flight 'Callsign'
                waypoints = @($flight.SelectNodes('FlightPlan/WPoint') | ForEach-Object { Point $_ })
            })
        }
        $missions.Add([ordered]@{
            guid = Field $node 'ID'
            name = Field $node 'Name'
            kind = $node.LocalName
            paths = $paths.ToArray()
            operation_name = Field $node 'OperationName'
            priority_weight = Number $node 'PriorityWeight'
            after_mission_guids = SavedIds $node 'MissionStartTrigger_MissionCompleted'
            prerequisites_enabled = Flag $node 'MissionStartTrigger_MissionCompleted_Enabled'
            start_offset_seconds = Number $node 'MissionStartTrigger_Time'
            start_time_enabled = Flag $node 'MissionStartTrigger_Time_Enabled'
            complete_after_seconds = Number $node 'MissionCompletedTrigger_ElapsedTime'
            completion_enabled = Flag $node 'MissionCompletedTrigger_ElapsedTime_Enabled'
            use_flight_plan = Flag $node 'UseFlightplan'
            flights = $flights.ToArray()
        })
    }
    $duration = Field $Root 'Duration'
    $durationSeconds = $null
    if ($duration) { $durationSeconds = [TimeSpan]::FromTicks([long]$duration).TotalSeconds }
    return [ordered]@{
        scenario_guid = Field $Root 'ObjectID'
        title = Field $Root 'Title'
        saved_time = DateText (Field $Root 'Time')
        start_time = DateText (Field $Root 'StartTime')
        duration_seconds = $durationSeconds
        'database' = Field $Root 'DBUsed'
        unit_count = $unitCount
        point_count = $pointCount
        mission_count = $missionCount
        operation = SavedOperation $Side
        units = $units.ToArray()
        points = $points.ToArray()
        missions = $missions.ToArray()
    }
}

try {
    Set-Location -LiteralPath $GameRoot

    $commandAssemblyPath = Join-Path -Path $GameRoot -ChildPath "Command.exe"
    if (-not (Test-Path -LiteralPath $commandAssemblyPath -PathType Leaf)) {
        throw "Command.exe was not found in the configured game root."
    }
    if (-not (Test-Path -LiteralPath $ScenarioPath -PathType Leaf)) {
        throw "The active scenario file was not found."
    }

    $assembly = [Reflection.Assembly]::LoadFrom($commandAssemblyPath)
    $containerType = $assembly.GetType("Command_Core.ScenContainer", $true)
    # LoadFromFile opens some Workshop files for writing. This path only needs read access.
    $serializer = [System.Xml.Serialization.XmlSerializer]::new(
        $containerType, [System.Xml.Serialization.XmlRootAttribute]::new('ScenContainer')
    )
    $stream = [IO.File]::OpenRead($ScenarioPath)
    try { $container = $serializer.Deserialize($stream) } finally { $stream.Dispose() }
    $scenarioXml = [string]$container.GetScenarioObject_AsXML()

    $document = New-Object System.Xml.XmlDocument
    $document.XmlResolver = $null
    $document.PreserveWhitespace = $true
    $document.LoadXml($scenarioXml)
    $root = $document.DocumentElement
    if ($null -eq $root -or ($root.Name -ne "Scenario" -and $root.Name -ne "ContentScenario")) {
        throw "The scenario XML has an unsupported root element."
    }

    if ($SavedSnapshot) {
        $PlayerSideGuid = Field $root 'CurrentSide'
        if (!$PlayerSideGuid) { throw "No saved player side (CurrentSide) in this scenario." }
    }
    $matchingNodes = New-Object System.Collections.Generic.List[System.Xml.XmlNode]
    foreach ($node in $root.SelectNodes("Sides/Side")) {
        $idNode = $node.SelectSingleNode("ID")
        if (
            $null -ne $idNode -and
            ([string]::Equals(
                $idNode.InnerText.Trim(),
                $PlayerSideGuid.Trim(),
                [StringComparison]::OrdinalIgnoreCase
            ) -or ($SavedSnapshot -and (Field $node 'Name') -eq $PlayerSideGuid))
        ) {
            $matchingNodes.Add($node)
        }
    }
    if ($matchingNodes.Count -ne 1) {
        throw "The player side did not identify exactly one side in the scenario file."
    }

    # Only deserialize the selected player's side. Keep the original node for ordered paths.
    $originalSide = $matchingNodes[0]
    $PlayerSideGuid = Field $originalSide 'ID'
    if (!$PlayerSideGuid) { throw "The selected side has no ID." }
    $scenarioType = $assembly.GetType("Command_Core.Scenario", $true)
    $scenario = [Activator]::CreateInstance($scenarioType)
    $scenarioObjectType = $assembly.GetType("Command_Core.ScenarioObject", $true)
    $dictionaryType = [Collections.Concurrent.ConcurrentDictionary``2].MakeGenericType(
        [string],
        $scenarioObjectType
    )
    $dictionary = [Activator]::CreateInstance($dictionaryType)
    $sideType = $assembly.GetType("Command_Core.Side", $true)
    $selectedNode = [Xml.XmlNode]$matchingNodes[0]
    $selectedSide = $sideType::FromXML(
        [ref]$selectedNode,
        [ref]$scenario,
        [ref]$dictionary,
        $null
    )
    if ($null -eq $selectedSide) {
        throw "CMO could not deserialize the live player's side briefing."
    }

    $reply = [ordered]@{
        ok = $true
        scenario_description = [string]$container.ScenDescription
        player_side_guid = $PlayerSideGuid.Trim()
        player_side_name = [string]$selectedSide.Name
        side_briefing = [string]$selectedSide.Briefing
        scoring = [ordered]@{
            major_defeat = [int]$selectedSide.Scoring_MajorDefeat
            minor_defeat = [int]$selectedSide.Scoring_MinorDefeat
            average = [int]$selectedSide.Scoring_Average
            minor_victory = [int]$selectedSide.Scoring_MinorVictory
            major_victory = [int]$selectedSide.Scoring_MajorVictory
        }
    }
    if ($SavedSnapshot) {
        $incomplete = $false
        $reply.snapshot = SavedData $root $originalSide ([ref]$incomplete)
        $reply.units_incomplete = $incomplete
    }
    Write-JsonResult $reply
}
catch {
    Write-JsonResult ([ordered]@{
        ok = $false
        error = $_.Exception.Message
    })
    exit 1
}
